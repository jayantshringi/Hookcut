"""Step 5: Reframe landscape clips to 9:16 (1080x1920) with smoothed face tracking."""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import cv2

from backend.cut import find_ffmpeg

logger = logging.getLogger("hookcut.reframe")

TARGET_W = 1080
TARGET_H = 1920


@dataclass
class FaceBox:
    cx: float
    cy: float
    width: float
    height: float
    score: float = 1.0


@dataclass
class CropKeyframe:
    time_sec: float
    center_x: float
    center_y: float


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, v))


def _median3(a: float, b: float, c: float) -> float:
    return sorted((a, b, c))[1]


def classify_frame_shot(
    faces: Sequence[FaceBox],
    min_face_width: float = 0.04,
) -> Tuple[float, float]:
    """Choose normalized (center_x, center_y) for one sampled frame; fallback to center."""
    valid = [
        f for f in faces
        if f.score >= 0.45 and f.width >= min_face_width and f.height >= min_face_width
    ]
    valid.sort(key=lambda f: f.width * f.height, reverse=True)

    if not valid:
        return 0.5, 0.5

    primary = valid[0]
    if len(valid) >= 2:
        secondary = valid[1]
        primary_area = max(1e-6, primary.width * primary.height)
        size_ratio = (secondary.width * secondary.height) / primary_area
        if size_ratio >= 0.48 and abs(secondary.cx - primary.cx) >= 0.16:
            return 0.5, 0.5

    # Slight upward bias keeps eyes near upper-third of 9:16 frame
    return _clamp01(primary.cx), _clamp01(primary.cy - primary.height * 0.05)


def smooth_crop_path(
    samples: Sequence[Tuple[float, List[FaceBox]]],
    ema_alpha: float = 0.28,
    dead_zone: float = 0.03,
    max_pan_speed_per_sec: float = 0.45,
) -> List[CropKeyframe]:
    """Ported from src/reframe/cropSmoothing.ts: 3-tap median + dead-zone + velocity-clamped EMA."""
    if not samples:
        return [CropKeyframe(time_sec=0.0, center_x=0.5, center_y=0.5)]

    raw: List[CropKeyframe] = []
    for t, faces in sorted(samples, key=lambda x: x[0]):
        cx, cy = classify_frame_shot(faces)
        raw.append(CropKeyframe(time_sec=t, center_x=cx, center_y=cy))

    # 3-tap median filter to reject single-frame outliers
    demed: List[CropKeyframe] = []
    for i, item in enumerate(raw):
        if i == 0 or i == len(raw) - 1:
            demed.append(item)
        else:
            demed.append(
                CropKeyframe(
                    time_sec=item.time_sec,
                    center_x=_median3(raw[i - 1].center_x, item.center_x, raw[i + 1].center_x),
                    center_y=_median3(raw[i - 1].center_y, item.center_y, raw[i + 1].center_y),
                )
            )

    smoothed: List[CropKeyframe] = [demed[0]]
    cur_x = demed[0].center_x
    cur_y = demed[0].center_y

    for i in range(1, len(demed)):
        step = demed[i]
        dt = max(0.05, step.time_sec - demed[i - 1].time_sec)
        dx = step.center_x - cur_x
        dy = step.center_y - cur_y
        dist = (dx * dx + dy * dy) ** 0.5

        if dist > dead_zone:
            ema_x = cur_x + ema_alpha * dx
            ema_y = cur_y + ema_alpha * dy
            step_dx = ema_x - cur_x
            step_dy = ema_y - cur_y
            step_dist = (step_dx * step_dx + step_dy * step_dy) ** 0.5
            max_step = max_pan_speed_per_sec * dt
            if step_dist > max_step and step_dist > 1e-6:
                scale = max_step / step_dist
                cur_x += step_dx * scale
                cur_y += step_dy * scale
            else:
                cur_x = ema_x
                cur_y = ema_y

        smoothed.append(
            CropKeyframe(
                time_sec=step.time_sec,
                center_x=round(_clamp01(cur_x), 4),
                center_y=round(_clamp01(cur_y), 4),
            )
        )

    return smoothed


_BLAZEFACE_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_detector/"
    "blaze_face_short_range/float16/1/blaze_face_short_range.tflite"
)
_BLAZEFACE_PATH = Path(__file__).resolve().parent / "models" / "blaze_face_short_range.tflite"


def _ensure_blazeface_model() -> Path:
    if _BLAZEFACE_PATH.exists() and _BLAZEFACE_PATH.stat().st_size > 10_000:
        return _BLAZEFACE_PATH
    import requests

    _BLAZEFACE_PATH.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Downloading MediaPipe BlazeFace model to %s...", _BLAZEFACE_PATH)
    resp = requests.get(_BLAZEFACE_URL, timeout=30)
    resp.raise_for_status()
    if len(resp.content) < 10_000:
        raise RuntimeError("Downloaded BlazeFace model file is unexpectedly small.")
    _BLAZEFACE_PATH.write_bytes(resp.content)
    return _BLAZEFACE_PATH


class _FaceDetector:
    """MediaPipe Tasks FaceDetector (BlazeFace); falls back to center-crop if unavailable."""

    def __init__(self) -> None:
        self._detector = None
        self._mp = None
        try:
            import mediapipe as mp  # type: ignore
            from mediapipe.tasks import python as mp_python  # type: ignore
            from mediapipe.tasks.python import vision  # type: ignore

            model_path = _ensure_blazeface_model()
            options = vision.FaceDetectorOptions(
                base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
                min_detection_confidence=0.45,
            )
            self._detector = vision.FaceDetector.create_from_options(options)
            self._mp = mp
            logger.info("Using MediaPipe Tasks FaceDetector (BlazeFace)")
        except Exception as exc:
            logger.warning("MediaPipe FaceDetector unavailable (%s); falling back to center crop.", exc)

    def detect(self, bgr_frame) -> List[FaceBox]:
        if self._detector is None or self._mp is None:
            return []
        h, w = bgr_frame.shape[:2]
        if w <= 0 or h <= 0:
            return []

        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        mp_image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        res = self._detector.detect(mp_image)
        faces: List[FaceBox] = []
        if res and res.detections:
            for det in res.detections:
                bbox = det.bounding_box
                score = float(det.categories[0].score) if det.categories else 0.8
                faces.append(
                    FaceBox(
                        cx=(bbox.origin_x + bbox.width / 2.0) / w,
                        cy=(bbox.origin_y + bbox.height / 2.0) / h,
                        width=bbox.width / w,
                        height=bbox.height / h,
                        score=score,
                    )
                )
        return faces

    def close(self) -> None:
        if self._detector is not None:
            self._detector.close()


def _interpolate_center(keyframes: Sequence[CropKeyframe], time_sec: float) -> Tuple[float, float]:
    if len(keyframes) == 1 or time_sec <= keyframes[0].time_sec:
        return keyframes[0].center_x, keyframes[0].center_y
    if time_sec >= keyframes[-1].time_sec:
        return keyframes[-1].center_x, keyframes[-1].center_y

    # Binary search / linear scan (keyframes are ~4 per sec, so small list)
    for i in range(1, len(keyframes)):
        if keyframes[i].time_sec >= time_sec:
            prev = keyframes[i - 1]
            curr = keyframes[i]
            span = max(1e-6, curr.time_sec - prev.time_sec)
            alpha = (time_sec - prev.time_sec) / span
            cx = prev.center_x + alpha * (curr.center_x - prev.center_x)
            cy = prev.center_y + alpha * (curr.center_y - prev.center_y)
            return cx, cy
    return keyframes[-1].center_x, keyframes[-1].center_y


def reframe_to_vertical(
    input_clip: Path,
    output_path: Path,
    sample_fps: float = 4.0,
) -> Path:
    """Reframe a clip to 1080x1920 (9:16) with smoothed face tracking."""
    ffmpeg = find_ffmpeg()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    cap = cv2.VideoCapture(str(input_clip))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video for reframing: {input_clip}")

    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        sample_step = max(1, int(round(fps / sample_fps)))

        detector = _FaceDetector()
        samples: List[Tuple[float, List[FaceBox]]] = []
        frame_idx = 0

        try:
            while True:
                ret, frame = cap.read()
                if not ret:
                    break
                if frame_idx % sample_step == 0:
                    faces = detector.detect(frame)
                    samples.append((frame_idx / fps, faces))
                frame_idx += 1
        finally:
            detector.close()

        keyframes = smooth_crop_path(samples)

        # Compute 9:16 crop window inside source dimensions
        crop_h = src_h
        crop_w = int(round(src_h * 9.0 / 16.0))
        if crop_w > src_w:
            crop_w = src_w
            crop_h = int(round(src_w * 16.0 / 9.0))
        crop_w = max(2, crop_w - (crop_w % 2))
        crop_h = max(2, crop_h - (crop_h % 2))

        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

        cmd = [
            ffmpeg,
            "-y",
            "-f",
            "rawvideo",
            "-vcodec",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{TARGET_W}x{TARGET_H}",
            "-r",
            f"{fps:.6f}",
            "-i",
            "pipe:0",
            "-i",
            str(input_clip),
            "-map",
            "0:v:0",
            "-map",
            "1:a?",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "19",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        assert proc.stdin is not None

        render_idx = 0
        interp_mode = cv2.INTER_AREA if crop_w > TARGET_W else cv2.INTER_LINEAR
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            cx, cy = _interpolate_center(keyframes, render_idx / fps)
            x0 = int(round(cx * src_w - crop_w / 2.0))
            y0 = int(round(cy * src_h - crop_h / 2.0))
            x0 = max(0, min(src_w - crop_w, x0))
            y0 = max(0, min(src_h - crop_h, y0))

            cropped = frame[y0 : y0 + crop_h, x0 : x0 + crop_w]
            resized = cv2.resize(cropped, (TARGET_W, TARGET_H), interpolation=interp_mode)
            proc.stdin.write(resized.tobytes())
            render_idx += 1

        proc.stdin.close()
        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        ret_code = proc.wait()
        if ret_code != 0:
            raise RuntimeError(
                f"ffmpeg reframe failed (code {ret_code}): {stderr_bytes.decode(errors='ignore')[-500:]}"
            )
    finally:
        cap.release()

    return output_path
