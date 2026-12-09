"""Step 3: Identify viral short-form clips using Gemini 2.5 Flash structured output + post-checks."""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Optional, Sequence

from google import genai
from google.genai import types

from backend.models import (
    ClipCandidate,
    ClipListResponse,
    Transcript,
    TranscriptSegment,
    WordTimestamp,
)

logger = logging.getLogger("hookcut.find_clips")

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
FALLBACK_MODELS = [
    GEMINI_MODEL,
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
]
LONG_VIDEO_THRESHOLD_SEC = 45 * 60
CHUNK_DURATION_SEC = 30 * 60  # 30-minute chunks with 90s overlap for >45m podcasts
CHUNK_OVERLAP_SEC = 90

_MODEL_PREF_LOCK = threading.Lock()
_PREFERRED_MODEL: Optional[str] = None


def _build_system_prompt(min_clips: int, max_clips: int) -> str:
    return (
        "You are an expert short-form video editor turning a long video into viral 9:16 Reels/Shorts.\n"
        f"Select {min_clips} to {max_clips} standalone clips from the timestamped transcript.\n\n"
        "STRICT RULES:\n"
        "- Each clip MUST be 30 to 90 seconds long (ideal: 45-60 seconds).\n"
        "- Complete thought only: never cut mid-sentence. Must be standalone (no prior context needed).\n"
        "- Strong hook in the first 3 seconds (bold claim, question, surprising fact, conflict, or strong emotion).\n"
        "- Skip intros, outros, sponsor reads, small talk, and dead air.\n"
        "- No overlapping clips. Use ONLY timestamps that appear in the transcript.\n"
        "- viral_score is 1-100 and MUST be strict: 90+ exceptional, 75-89 strong, 60-74 decent, below 60 skip.\n"
        "- Titles MUST match the language style of the video (if Hinglish, write a Hinglish title in Roman script), max 70 characters.\n"
        "- Include 5-8 relevant hashtags per clip (each starting with #).\n"
    )


def format_transcript_for_llm(segments: Sequence[TranscriptSegment]) -> str:
    """Compact adjacent short segments into ~12s blocks to reduce tokens on 2-3h videos."""
    if not segments:
        return ""
    lines: List[str] = []
    block_start = segments[0].start
    block_end = segments[0].end
    block_texts: List[str] = [segments[0].text]
    word_count = len(segments[0].text.split())

    for seg in segments[1:]:
        dur = seg.end - block_start
        seg_words = len(seg.text.split())
        if dur <= 12.0 and (word_count + seg_words) <= 38 and (seg.start - block_end) <= 1.2:
            block_end = seg.end
            block_texts.append(seg.text)
            word_count += seg_words
        else:
            lines.append(f"[{block_start:.2f} - {block_end:.2f}] {' '.join(block_texts)}")
            block_start = seg.start
            block_end = seg.end
            block_texts = [seg.text]
            word_count = seg_words

    lines.append(f"[{block_start:.2f} - {block_end:.2f}] {' '.join(block_texts)}")
    return "\n".join(lines)


def _chunk_segments(
    segments: Sequence[TranscriptSegment],
    chunk_sec: float = CHUNK_DURATION_SEC,
    overlap_sec: float = CHUNK_OVERLAP_SEC,
) -> List[List[TranscriptSegment]]:
    """Split segments into overlapping time windows so clips at boundaries are never lost."""
    if not segments:
        return []
    total_end = segments[-1].end
    start_t = segments[0].start
    step = max(60.0, chunk_sec - overlap_sec)
    chunks: List[List[TranscriptSegment]] = []

    while start_t < total_end:
        end_t = start_t + chunk_sec
        chunk = [s for s in segments if s.end > start_t and s.start < end_t]
        if chunk:
            chunks.append(chunk)
        if end_t >= total_end:
            break
        start_t += step
    return chunks


# ---------------------------------------------------------------------------
# Post-checks (ported from src/scoring/boundarySnap.ts + config/scoring.json)
# ---------------------------------------------------------------------------

def snap_to_word_boundaries(
    raw_start: float,
    raw_end: float,
    words: Sequence[WordTimestamp],
    total_duration: float,
    lead_pad_sec: float = 0.08,
    tail_pad_sec: float = 0.12,
) -> tuple[float, float]:
    """Snap [raw_start, raw_end] to word boundaries so cuts never split a word."""
    clamped_start = max(0.0, min(raw_start, total_duration))
    clamped_end = max(clamped_start, min(raw_end, total_duration))

    if not words:
        return round(clamped_start, 3), round(clamped_end, 3)

    start_idx = next((i for i, w in enumerate(words) if w.end > clamped_start), len(words) - 1)
    start_word = words[start_idx]
    if clamped_start > (start_word.start + start_word.end) / 2.0 and start_idx + 1 < len(words):
        start_idx += 1

    end_idx = -1
    for i in range(len(words) - 1, -1, -1):
        if words[i].start < clamped_end:
            end_idx = i
            break
    if end_idx == -1:
        end_idx = 0
    end_word = words[end_idx]
    if clamped_end < (end_word.start + end_word.end) / 2.0 and end_idx - 1 >= start_idx:
        end_idx -= 1

    if end_idx < start_idx:
        end_idx = start_idx

    first_word = words[start_idx]
    last_word = words[end_idx]

    prev_end = words[start_idx - 1].end if start_idx > 0 else 0.0
    max_lead = max(0.0, (first_word.start - prev_end) * 0.45)
    snapped_start = max(0.0, first_word.start - min(lead_pad_sec, max_lead))

    next_start = words[end_idx + 1].start if end_idx < len(words) - 1 else total_duration
    max_tail = max(0.0, (next_start - last_word.end) * 0.45)
    snapped_end = min(total_duration, last_word.end + min(tail_pad_sec, max_tail))

    return round(snapped_start, 3), round(max(snapped_start + 0.1, snapped_end), 3)


def filter_by_duration(
    clips: Sequence[ClipCandidate],
    min_sec: float = 30.0,
    max_sec: float = 90.0,
) -> List[ClipCandidate]:
    """Keep only clips whose duration is within [min_sec, max_sec]."""
    kept: List[ClipCandidate] = []
    for clip in clips:
        dur = clip.end - clip.start
        if min_sec <= dur <= max_sec:
            kept.append(clip)
        else:
            logger.debug(
                "Dropped clip '%s' (duration %.1fs outside [%.0f, %.0f])",
                clip.title,
                dur,
                min_sec,
                max_sec,
            )
    return kept


def remove_overlaps(clips: Sequence[ClipCandidate]) -> List[ClipCandidate]:
    """Remove overlapping clips, keeping the one with higher viral_score."""
    ordered = sorted(clips, key=lambda c: c.viral_score, reverse=True)
    kept: List[ClipCandidate] = []
    for cand in ordered:
        overlaps = any(
            not (cand.end <= existing.start or cand.start >= existing.end)
            for existing in kept
        )
        if not overlaps:
            kept.append(cand)
        else:
            logger.debug(
                "Dropped overlapping clip '%s' (score=%d)", cand.title, cand.viral_score
            )
    kept.sort(key=lambda c: c.start)
    return kept


def postprocess_clips(
    clips: Sequence[ClipCandidate],
    transcript: Transcript,
    max_clips: int = 8,
    min_score: int = 60,
) -> List[ClipCandidate]:
    """Snap boundaries to words, filter 30-90s, drop <60 score if plenty, remove overlaps."""
    all_words = transcript.words
    snapped: List[ClipCandidate] = []
    for c in clips:
        s, e = snap_to_word_boundaries(c.start, c.end, all_words, transcript.duration_sec)
        title = c.title.strip()[:70]
        tags = [t if t.startswith("#") else f"#{t}" for t in c.hashtags[:8]]
        snapped.append(
            c.model_copy(
                update={
                    "start": s,
                    "end": e,
                    "title": title,
                    "hashtags": tags,
                }
            )
        )

    valid_dur = filter_by_duration(snapped, min_sec=30.0, max_sec=90.0)
    non_overlapping = remove_overlaps(valid_dur)

    strong = [c for c in non_overlapping if c.viral_score >= min_score]
    selected = strong if strong else non_overlapping
    selected.sort(key=lambda c: c.viral_score, reverse=True)
    return selected[:max_clips]


def _ordered_models() -> List[str]:
    with _MODEL_PREF_LOCK:
        pref = _PREFERRED_MODEL
    base = ([pref] if pref else []) + FALLBACK_MODELS
    return list(dict.fromkeys(base))


def _call_gemini_with_retry(
    client: genai.Client,
    system_prompt: str,
    transcript_text: str,
    language_hint: str,
    max_retries: int = 6,
) -> List[ClipCandidate]:
    global _PREFERRED_MODEL
    user_prompt = (
        f"Detected language: {language_hint}\n"
        "Analyze the following timestamped transcript and return the best viral short-form clips:\n\n"
        f"{transcript_text}"
    )

    models_to_try = _ordered_models()
    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        model_name = models_to_try[(attempt - 1) % len(models_to_try)]
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.4,
                    response_mime_type="application/json",
                    response_schema=ClipListResponse,
                ),
            )
            with _MODEL_PREF_LOCK:
                _PREFERRED_MODEL = model_name
            parsed = response.parsed
            if isinstance(parsed, ClipListResponse):
                return parsed.clips
            if response.text:
                return ClipListResponse.model_validate_json(response.text).clips
            raise ValueError("Empty response from Gemini.")
        except Exception as exc:
            last_err = exc
            logger.warning("Gemini call failed on %s (attempt %d/%d): %s", model_name, attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(min(4, 1.5 * attempt))

    raise RuntimeError(f"Gemini clip selection failed after {max_retries} attempts: {last_err}")


def find_clips(
    transcript: Transcript,
    target_clips: int = 8,
    api_key: Optional[str] = None,
) -> List[ClipCandidate]:
    """Find and rank 5-10 viral clips from a transcript using Gemini Flash (parallel chunks for >45m)."""
    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add it to .env or your environment variables."
        )

    client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=35_000))

    if transcript.duration_sec > LONG_VIDEO_THRESHOLD_SEC:
        chunks = _chunk_segments(transcript.segments, CHUNK_DURATION_SEC, CHUNK_OVERLAP_SEC)
        per_chunk_min = 3
        per_chunk_max = max(4, min(6, (target_clips + len(chunks) - 1) // len(chunks) + 2))
        chunk_prompt = _build_system_prompt(per_chunk_min, per_chunk_max)
        print(
            f"[find_clips] Long video ({transcript.duration_sec / 60:.1f}m); "
            f"analyzing {len(chunks)} overlapping 30m chunks in parallel..."
        )
        raw_clips: List[ClipCandidate] = []
        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
            futures = {
                pool.submit(
                    _call_gemini_with_retry,
                    client,
                    chunk_prompt,
                    format_transcript_for_llm(chunk),
                    transcript.language,
                ): idx
                for idx, chunk in enumerate(chunks, start=1)
            }
            for fut in as_completed(futures):
                c_idx = futures[fut]
                res = fut.result()
                print(f"[find_clips] Chunk {c_idx}/{len(chunks)} returned {len(res)} candidates.")
                raw_clips.extend(res)
    else:
        min_req = max(5, target_clips)
        max_req = min(14, target_clips + 4)
        system_prompt = _build_system_prompt(min_req, max_req)
        full_text = format_transcript_for_llm(transcript.segments)
        print(f"[find_clips] Sending transcript ({len(transcript.segments)} segments) to {GEMINI_MODEL}...")
        raw_clips = _call_gemini_with_retry(client, system_prompt, full_text, transcript.language)

    final_clips = postprocess_clips(raw_clips, transcript, max_clips=target_clips)
    print(f"[find_clips] Selected {len(final_clips)} clips (from {len(raw_clips)} candidates).")
    return final_clips
