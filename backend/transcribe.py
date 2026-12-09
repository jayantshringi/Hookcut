"""Step 2: Fast batched transcription with faster-whisper (word-level timestamps + disk cache)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple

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
from faster_whisper import BatchedInferencePipeline, WhisperModel

from backend.cut import find_ffmpeg
from backend.models import Transcript, TranscriptSegment, WordTimestamp

logger = logging.getLogger("hookcut.transcribe")

_MODEL_CACHE_LOCK = threading.Lock()
_MODEL_CACHE: Dict[Tuple[str, str, str], Tuple[WhisperModel, BatchedInferencePipeline]] = {}


def _get_batched_pipeline(model_size: str, device: str, compute_type: str) -> BatchedInferencePipeline:
    key = (model_size, device, compute_type)
    with _MODEL_CACHE_LOCK:
        cached = _MODEL_CACHE.get(key)
        if cached is not None:
            return cached[1]
        mdl = WhisperModel(model_size, device=device, compute_type=compute_type)
        batched = BatchedInferencePipeline(model=mdl)
        _MODEL_CACHE[key] = (mdl, batched)
        return batched


def _decode_audio_16k_mono(video_path: Path) -> np.ndarray:
    """Decode video_path audio to 16kHz mono float32 via temp file (low peak RAM for 2-3h videos)."""
    ffmpeg = find_ffmpeg()
    with tempfile.NamedTemporaryFile(suffix=".pcm", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        cmd = [
            ffmpeg,
            "-y",
            "-nostdin",
            "-threads",
            "0",
            "-i",
            str(video_path),
            "-vn",
            "-f",
            "s16le",
            "-ac",
            "1",
            "-acodec",
            "pcm_s16le",
            "-ar",
            "16000",
            str(tmp_path),
        ]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0:
            raise RuntimeError(
                f"ffmpeg audio decode failed (code {proc.returncode}): {proc.stderr.decode(errors='ignore')[-400:]}"
            )
        pcm = np.fromfile(tmp_path, dtype=np.int16)
        audio = pcm.astype(np.float32)
        audio *= 1.0 / 32768.0
        return audio
    finally:
        tmp_path.unlink(missing_ok=True)


def _select_device_and_compute() -> tuple[str, str]:
    """Use CUDA float16 only if CUDA GPU is available; otherwise CPU int8."""
    try:
        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


def _split_words_into_segments(
    words: List[WordTimestamp],
    pause_sec: float = 0.7,
    max_words: int = 18,
) -> List[TranscriptSegment]:
    """Split batched Whisper words into crisp sentence/clause segments for Gemini."""
    if not words:
        return []
    segments: List[TranscriptSegment] = []
    cur: List[WordTimestamp] = []

    for w in words:
        if cur:
            gap = w.start - cur[-1].end
            ends_sentence = cur[-1].text.endswith((".", "!", "?", "।"))
            if ends_sentence or gap >= pause_sec or len(cur) >= max_words:
                segments.append(
                    TranscriptSegment(
                        start=cur[0].start,
                        end=cur[-1].end,
                        text=" ".join(item.text for item in cur),
                        words=cur,
                    )
                )
                cur = []
        cur.append(w)

    if cur:
        segments.append(
            TranscriptSegment(
                start=cur[0].start,
                end=cur[-1].end,
                text=" ".join(item.text for item in cur),
                words=cur,
            )
        )
    return segments


def transcribe_video(
    video_path: Path,
    video_id: str,
    cache_dir: Path,
    model_size: str = "small",
    language: str = "auto",
) -> Transcript:
    """Transcribe video_path with batched word-level timestamps and cache JSON to disk."""
    lang_key = language if language and language != "auto" else "auto"
    cache_path = cache_dir / f"transcript_{model_size}_{lang_key}.json"
    if cache_path.exists():
        print(f"[transcribe] Using cached transcript: {cache_path}")
        return Transcript.model_validate_json(cache_path.read_text(encoding="utf-8"))

    audio = _decode_audio_16k_mono(video_path)
    lang_arg: Optional[str] = None if lang_key == "auto" else lang_key

    def _run_transcribe(dev: str, ctype: str):
        batch_sz = 16 if dev == "cuda" else 4
        print(
            f"[transcribe] Loading faster-whisper '{model_size}' batched "
            f"(device={dev}, compute_type={ctype}, batch_size={batch_sz}, language={lang_key})..."
        )
        pipeline = _get_batched_pipeline(model_size, dev, ctype)
        segs_iter, tr_info = pipeline.transcribe(
            audio,
            batch_size=batch_sz,
            language=lang_arg,
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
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

    all_words: list[WordTimestamp] = []
    fallback_segments: list[TranscriptSegment] = []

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
        if seg_text and not seg_words:
            fallback_segments.append(
                TranscriptSegment(
                    start=round(float(seg.start), 3),
                    end=round(float(seg.end), 3),
                    text=seg_text,
                    words=[],
                )
            )

    segments = _split_words_into_segments(all_words) if all_words else fallback_segments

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
