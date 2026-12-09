"""Step 5 (fused with Step 4 & 6): Single-pass 9:16 reframing, ASS caption burn-in, and loudness normalization."""

from __future__ import annotations

import logging
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import cv2
import numpy as np

from backend.captions import build_ass_filter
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
    mode: str = "face-follow"


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, v))


def _median3(a: float, b: float, c: float) -> float:
    return sorted((a, b, c))[1]


def classify_frame_with_mode(
    faces: Sequence[FaceBox],
    min_face_width: float = 0.04,
) -> Tuple[float, float, str]:
    """Choose normalized (center_x, center_y, mode) for one sampled frame."""
    valid = [
        f for f in faces
        if f.score >= 0.45 and f.width >= min_face_width and f.height >= min_face_width
    ]
    valid.sort(key=lambda f: f.width * f.height, reverse=True)

    if not valid:
        return 0.5, 0.5, "blurred-background"

    primary = valid[0]
    if len(valid) >= 2:
        secondary = valid[1]
        primary_area = max(1e-6, primary.width * primary.height)
        size_ratio = (secondary.width * secondary.height) / primary_area
        if size_ratio >= 0.48 and abs(secondary.cx - primary.cx) >= 0.16:
            return 0.5, 0.5, "blurred-background"

    # Slight upward bias keeps eyes near upper-third of 9:16 frame
    return _clamp01(primary.cx), _clamp01(primary.cy - primary.height * 0.05), "face-follow"


def classify_frame_shot(
    faces: Sequence[FaceBox],
    min_face_width: float = 0.04,
) -> Tuple[float, float]:
    """Backwards-compatible wrapper returning (center_x, center_y)."""
    cx, cy, _ = classify_frame_with_mode(faces, min_face_width=min_face_width)
    return cx, cy


def smooth_crop_path(
    samples: Sequence[Tuple[float, List[FaceBox]]],
    ema_alpha: float = 0.28,
    dead_zone: float = 0.03,
    max_pan_speed_per_sec: float = 0.45,
    min_mode_hold_sec: float = 0.75,
) -> List[CropKeyframe]:
    """Ported from src/reframe/cropSmoothing.ts: 3-tap median + hysteresis + dead-zone + velocity-clamped EMA."""
    if not samples:
        return [CropKeyframe(time_sec=0.0, center_x=0.5, center_y=0.5, mode="blurred-background")]

    raw: List[CropKeyframe] = []
    for t, faces in sorted(samples, key=lambda x: x[0]):
        cx, cy, mode = classify_frame_with_mode(faces)
        raw.append(CropKeyframe(time_sec=t, center_x=cx, center_y=cy, mode=mode))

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
                    mode=item.mode,
                )
            )

    smoothed: List[CropKeyframe] = [demed[0]]
    cur_x = demed[0].center_x
    cur_y = demed[0].center_y
    active_mode = demed[0].mode
    cand_mode: Optional[str] = None
    cand_since = demed[0].time_sec

    for i in range(1, len(demed)):
        step = demed[i]
        dt = max(0.05, step.time_sec - demed[i - 1].time_sec)

        if step.mode != active_mode:
            if cand_mode != step.mode:
                cand_mode = step.mode
                cand_since = step.time_sec
            elif step.time_sec - cand_since >= min_mode_hold_sec:
                active_mode = step.mode
                cand_mode = None
        else:
            cand_mode = None

        target_x = 0.5 if active_mode == "blurred-background" else step.center_x
        target_y = 0.5 if active_mode == "blurred-background" else step.center_y

        dx = target_x - cur_x
        dy = target_y - cur_y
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
                mode=active_mode,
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
        self._lock = threading.Lock()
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
            logger.info("Initialized singleton MediaPipe Tasks FaceDetector (BlazeFace)")
        except Exception as exc:
            logger.warning("MediaPipe FaceDetector unavailable (%s); falling back to center crop.", exc)

    def detect_rgb(self, rgb_frame: np.ndarray) -> List[FaceBox]:
        if self._detector is None or self._mp is None:
            return []
        h, w = rgb_frame.shape[:2]
        if w <= 0 or h <= 0:
            return []

        with self._lock:
            mp_image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb_frame)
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

    def detect(self, bgr_frame: np.ndarray) -> List[FaceBox]:
        return self.detect_rgb(cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB))


_SHARED_DETECTOR: Optional[_FaceDetector] = None
_SHARED_DETECTOR_LOCK = threading.Lock()


def get_face_detector() -> _FaceDetector:
    global _SHARED_DETECTOR
    with _SHARED_DETECTOR_LOCK:
        if _SHARED_DETECTOR is None:
            _SHARED_DETECTOR = _FaceDetector()
        return _SHARED_DETECTOR


def _interpolate_keyframe(keyframes: Sequence[CropKeyframe], time_sec: float) -> Tuple[float, float, str]:
    if len(keyframes) == 1 or time_sec <= keyframes[0].time_sec:
        k = keyframes[0]
        return k.center_x, k.center_y, k.mode
    if time_sec >= keyframes[-1].time_sec:
        k = keyframes[-1]
        return k.center_x, k.center_y, k.mode

    for i in range(1, len(keyframes)):
        if keyframes[i].time_sec >= time_sec:
            prev = keyframes[i - 1]
            curr = keyframes[i]
            span = max(1e-6, curr.time_sec - prev.time_sec)
            alpha = (time_sec - prev.time_sec) / span
            cx = prev.center_x + alpha * (curr.center_x - prev.center_x)
            cy = prev.center_y + alpha * (curr.center_y - prev.center_y)
            return cx, cy, prev.mode
    k = keyframes[-1]
    return k.center_x, k.center_y, k.mode


def _probe_video_stream(video_path: Path) -> Tuple[int, int, float]:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video: {video_path}")
    try:
        src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        if fps <= 0 or fps > 120:
            fps = 30.0
        return src_w, src_h, fps
    finally:
        cap.release()


def _sample_faces_ffmpeg(
    ffmpeg: str,
    source_video: Path,
    start: float,
    duration: float,
    src_w: int,
    src_h: int,
    sample_fps: float = 4.0,
) -> List[Tuple[float, List[FaceBox]]]:
    """Decode only ~4 fps at <=640px width for fast BlazeFace detection."""
    det_w = min(src_w, 640)
    det_w -= det_w % 2
    det_h = max(2, int(round(src_h * det_w / max(1, src_w))))
    det_h -= det_h % 2

    cmd = [
        ffmpeg,
        "-nostdin",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(source_video),
        "-vf",
        f"fps={sample_fps},scale={det_w}:{det_h}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert proc.stdout is not None

    frame_bytes = det_w * det_h * 3
    detector = get_face_detector()
    samples: List[Tuple[float, List[FaceBox]]] = []
    idx = 0
    while True:
        buf = proc.stdout.read(frame_bytes)
        if len(buf) < frame_bytes:
            break
        rgb = np.frombuffer(buf, dtype=np.uint8).reshape((det_h, det_w, 3))
        faces = detector.detect_rgb(rgb)
        samples.append((idx / sample_fps, faces))
        idx += 1
    proc.wait()
    return samples


def _render_blurred_bg_frame(bgr_frame: np.ndarray, src_w: int, src_h: int) -> np.ndarray:
    """Render full landscape frame centered over a blurred, darkened 9:16 backdrop."""
    # Downscale tiny for super-fast Gaussian blur
    small = cv2.resize(bgr_frame, (90, 160), interpolation=cv2.INTER_AREA)
    blurred = cv2.GaussianBlur(small, (15, 15), 0)
    darkened = (blurred.astype(np.float32) * 0.42).astype(np.uint8)
    canvas = cv2.resize(darkened, (TARGET_W, TARGET_H), interpolation=cv2.INTER_LINEAR)

    fg_h = max(2, int(round(src_h * (TARGET_W / max(1, src_w)))))
    fg_h = min(TARGET_H, fg_h - (fg_h % 2))
    fg = cv2.resize(bgr_frame, (TARGET_W, fg_h), interpolation=cv2.INTER_AREA if src_w > TARGET_W else cv2.INTER_LINEAR)
    y_off = (TARGET_H - fg_h) // 2
    canvas[y_off : y_off + fg_h, 0:TARGET_W] = fg
    return canvas


def render_vertical_clip(
    source_video: Path,
    start: float,
    end: float,
    output_path: Path,
    ass_path: Optional[Path] = None,
    normalize_audio: bool = True,
    sample_fps: float = 4.0,
) -> Path:
    """Single-pass cut + BlazeFace 9:16 reframe + ASS caption burn + -14 LUFS audio normalization."""
    ffmpeg = find_ffmpeg()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    duration = max(0.1, end - start)

    src_w, src_h, fps = _probe_video_stream(source_video)
    out_fps = 30.0 if fps > 35.0 else fps
    samples = _sample_faces_ffmpeg(ffmpeg, source_video, start, duration, src_w, src_h, sample_fps=sample_fps)
    keyframes = smooth_crop_path(samples)

    crop_h = src_h
    crop_w = int(round(src_h * 9.0 / 16.0))
    if crop_w > src_w:
        crop_w = src_w
        crop_h = int(round(src_w * 16.0 / 9.0))
    crop_w = max(2, crop_w - (crop_w % 2))
    crop_h = max(2, crop_h - (crop_h % 2))

    # Decoder process: reads exact [start, end] frames once sequentially
    dec_cmd = [
        ffmpeg,
        "-nostdin",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(source_video),
        "-vf",
        f"fps={out_fps:.6f}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-",
    ]
    dec_proc = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert dec_proc.stdout is not None

    # Encoder process: single H.264 encode with optional ASS burn + loudnorm
    enc_cmd = [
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
        f"{out_fps:.6f}",
        "-i",
        "pipe:0",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(source_video),
        "-map",
        "0:v:0",
        "-map",
        "1:a?",
    ]
    if ass_path is not None and ass_path.exists():
        enc_cmd.extend(["-vf", build_ass_filter(ass_path)])
    if normalize_audio:
        enc_cmd.extend(["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"])

    enc_cmd.extend([
        "-c:v",
        "libx264",
        "-preset",
        "superfast",
        "-crf",
        "19",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        "-movflags",
        "+faststart",
        str(output_path),
    ])

    enc_proc = subprocess.Popen(
        enc_cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    assert enc_proc.stdin is not None
    assert enc_proc.stderr is not None

    # Drain stderr in a background thread to prevent OS pipe buffer deadlocks
    stderr_lines: List[bytes] = []

    def _drain_stderr() -> None:
        assert enc_proc.stderr is not None
        for line in enc_proc.stderr:
            stderr_lines.append(line)
            if len(stderr_lines) > 80:
                stderr_lines.pop(0)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    frame_bytes = src_w * src_h * 3
    interp_mode = cv2.INTER_AREA if crop_w > TARGET_W else cv2.INTER_LINEAR
    render_idx = 0

    try:
        while True:
            buf = dec_proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            frame = np.frombuffer(buf, dtype=np.uint8).reshape((src_h, src_w, 3))
            cx, cy, mode = _interpolate_keyframe(keyframes, render_idx / out_fps)

            if mode == "blurred-background" and src_w > src_h:
                out_frame = _render_blurred_bg_frame(frame, src_w, src_h)
            else:
                x0 = int(round(cx * src_w - crop_w / 2.0))
                y0 = int(round(cy * src_h - crop_h / 2.0))
                x0 = max(0, min(src_w - crop_w, x0))
                y0 = max(0, min(src_h - crop_h, y0))
                cropped = frame[y0 : y0 + crop_h, x0 : x0 + crop_w]
                out_frame = cv2.resize(cropped, (TARGET_W, TARGET_H), interpolation=interp_mode)

            enc_proc.stdin.write(out_frame.tobytes())
            render_idx += 1
    finally:
        dec_proc.stdout.close()
        dec_proc.wait()
        try:
            enc_proc.stdin.close()
        except OSError:
            pass

    ret_code = enc_proc.wait()
    stderr_thread.join(timeout=2)
    if ret_code != 0:
        err_tail = b"".join(stderr_lines).decode(errors="ignore")[-500:]
        raise RuntimeError(f"ffmpeg single-pass render failed (code {ret_code}): {err_tail}")
    return output_path


def reframe_to_vertical(
    input_clip: Path,
    output_path: Path,
    sample_fps: float = 4.0,
) -> Path:
    """Reframe an already-cut clip to 1080x1920 (9:16)."""
    cap = cv2.VideoCapture(str(input_clip))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video for reframing: {input_clip}")
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
    cap.release()
    dur = max(0.1, frames / max(1.0, fps))
    return render_vertical_clip(
        source_video=input_clip,
        start=0.0,
        end=dur,
        output_path=output_path,
        ass_path=None,
        normalize_audio=False,
        sample_fps=sample_fps,
    )
