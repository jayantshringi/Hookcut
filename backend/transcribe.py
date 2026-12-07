"""Step 2: Transcribe audio with faster-whisper (word-level timestamps + disk cache)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import ctranslate2
from faster_whisper import WhisperModel

from backend.models import Transcript, TranscriptSegment, WordTimestamp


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

    device, compute_type = _select_device_and_compute()
    print(
        f"[transcribe] Loading faster-whisper '{model_size}' "
        f"(device={device}, compute_type={compute_type}, language={lang_key})..."
    )
    model = WhisperModel(model_size, device=device, compute_type=compute_type)

    lang_arg: Optional[str] = None if lang_key == "auto" else lang_key
    segments_iter, info = model.transcribe(
        str(video_path),
        language=lang_arg,
        word_timestamps=True,
        vad_filter=True,
    )

    segments: list[TranscriptSegment] = []
    all_words: list[WordTimestamp] = []

    for seg in segments_iter:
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
