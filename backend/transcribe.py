"""Step 2: Transcribe audio with faster-whisper (word-level timestamps + disk cache)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")


def _register_nvidia_dll_dirs() -> None:
    """Add pip-installed nvidia/*/bin folders to Windows DLL search path."""
    if sys.platform != "win32":
        return
    for sp in sys.path:
        nvidia_dir = Path(sp) / "nvidia"
        if not nvidia_dir.is_dir():
            continue
        for bin_dir in nvidia_dir.glob("*/bin"):
            if bin_dir.is_dir():
                try:
                    os.add_dll_directory(str(bin_dir))
                except OSError:
                    pass
                if str(bin_dir) not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


_register_nvidia_dll_dirs()

import ctranslate2
import numpy as np
from faster_whisper import WhisperModel

from backend.cut import find_ffmpeg
from backend.models import Transcript, TranscriptSegment, WordTimestamp

logger = logging.getLogger("hookcut.transcribe")


def _decode_audio_16k_mono(video_path: Path) -> np.ndarray:
    """Decode video_path audio to 16kHz mono float32 numpy array via ffmpeg (bypasses PyAV)."""
    ffmpeg = find_ffmpeg()
    cmd = [
        ffmpeg,
        "-nostdin",
        "-threads",
        "0",
        "-i",
        str(video_path),
        "-f",
        "s16le",
        "-ac",
        "1",
        "-acodec",
        "pcm_s16le",
        "-ar",
        "16000",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg audio decode failed (code {proc.returncode}): {proc.stderr.decode(errors='ignore')[-400:]}"
        )
    return np.frombuffer(proc.stdout, np.int16).flatten().astype(np.float32) / 32768.0


def _select_device_and_compute() -> tuple[str, str]:
    """Use CUDA float16 only if CUDA GPU is available; otherwise CPU int8."""
    try:
        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


def transcribe_video(
    video_path: Path,
    video_id: str,
    cache_dir: Path,
    model_size: str = "small",
    language: str = "auto",
) -> Transcript:
    """Transcribe video_path with word-level timestamps and cache JSON to disk."""
    lang_key = language if language and language != "auto" else "auto"
    cache_path = cache_dir / f"transcript_{model_size}_{lang_key}.json"
    if cache_path.exists():
        print(f"[transcribe] Using cached transcript: {cache_path}")
        return Transcript.model_validate_json(cache_path.read_text(encoding="utf-8"))

    audio = _decode_audio_16k_mono(video_path)
    lang_arg: Optional[str] = None if lang_key == "auto" else lang_key

    def _run_transcribe(dev: str, ctype: str):
        print(
            f"[transcribe] Loading faster-whisper '{model_size}' "
            f"(device={dev}, compute_type={ctype}, language={lang_key})..."
        )
        mdl = WhisperModel(model_size, device=dev, compute_type=ctype)
        segs_iter, tr_info = mdl.transcribe(
            audio,
            language=lang_arg,
            word_timestamps=True,
            vad_filter=True,
        )
        return list(segs_iter), tr_info

    device, compute_type = _select_device_and_compute()
    try:
        raw_segments, info = _run_transcribe(device, compute_type)
    except Exception as exc:
        if device == "cuda":
            logger.warning("CUDA inference failed (%s); falling back to CPU int8.", exc)
            raw_segments, info = _run_transcribe("cpu", "int8")
        else:
            raise

    segments: list[TranscriptSegment] = []
    all_words: list[WordTimestamp] = []

    for seg in raw_segments:
        seg_words: list[WordTimestamp] = []
        for w in seg.words or []:
            txt = w.word.strip()
            if not txt:
                continue
            wt = WordTimestamp(
                text=txt,
                start=round(float(w.start), 3),
                end=round(float(w.end), 3),
                probability=round(float(getattr(w, "probability", 1.0)), 3),
            )
            seg_words.append(wt)
            all_words.append(wt)

        seg_text = seg.text.strip()
        if seg_text:
            segments.append(
                TranscriptSegment(
                    start=round(float(seg.start), 3),
                    end=round(float(seg.end), 3),
                    text=seg_text,
                    words=seg_words,
                )
            )

    detected_lang = getattr(info, "language", lang_key) or lang_key
    duration_sec = float(getattr(info, "duration", 0.0) or (segments[-1].end if segments else 0.0))

    transcript = Transcript(
        video_id=video_id,
        language=detected_lang,
        duration_sec=round(duration_sec, 3),
        segments=segments,
        words=all_words,
    )

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(transcript.model_dump_json(indent=2), encoding="utf-8")
    print(
        f"[transcribe] Detected language '{detected_lang}', "
        f"{len(segments)} segments, {len(all_words)} words. Cached to {cache_path}"
    )
    return transcript
