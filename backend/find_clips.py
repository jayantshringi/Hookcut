"""Step 3: Identify viral short-form clips using Gemini 2.5 Flash structured output + post-checks."""

from __future__ import annotations

import logging
import os
import time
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

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
FALLBACK_MODELS = [
    GEMINI_MODEL,
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
]
TWO_HOURS_SEC = 2 * 3600
CHUNK_DURATION_SEC = 35 * 60  # 35-minute chunks when video > 2 hours


def _build_system_prompt(target_clips: int) -> str:
    return (
        "You are an expert short-form video editor turning a long video into viral 9:16 Reels/Shorts.\n"
        f"Select {min(5, target_clips)} to {max(5, target_clips)} standalone clips from the timestamped transcript.\n\n"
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
    """Format transcript segments with [start - end] timestamps for Gemini."""
    return "\n".join(f"[{seg.start:.2f} - {seg.end:.2f}] {seg.text}" for seg in segments)


def _chunk_segments(
    segments: Sequence[TranscriptSegment],
    chunk_sec: float = CHUNK_DURATION_SEC,
) -> List[List[TranscriptSegment]]:
    if not segments:
        return []
    chunks: List[List[TranscriptSegment]] = []
    current: List[TranscriptSegment] = []
    chunk_start = segments[0].start
    for seg in segments:
        if current and (seg.end - chunk_start) > chunk_sec:
            chunks.append(current)
            current = []
            chunk_start = seg.start
        current.append(seg)
    if current:
        chunks.append(current)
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


def _call_gemini_with_retry(
    client: genai.Client,
    system_prompt: str,
    transcript_text: str,
    language_hint: str,
    max_retries: int = 6,
) -> List[ClipCandidate]:
    user_prompt = (
        f"Detected language: {language_hint}\n"
        "Analyze the following timestamped transcript and return the best viral short-form clips:\n\n"
        f"{transcript_text}"
    )

    models_to_try = list(dict.fromkeys(FALLBACK_MODELS))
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
                time.sleep(min(5, 2 * attempt))

    raise RuntimeError(f"Gemini clip selection failed after {max_retries} attempts: {last_err}")


def find_clips(
    transcript: Transcript,
    target_clips: int = 8,
    api_key: Optional[str] = None,
) -> List[ClipCandidate]:
    """Find and rank 5-10 viral clips from a transcript using Gemini 2.5 Flash."""
    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add it to .env or your environment variables."
        )

    client = genai.Client(api_key=key)
    system_prompt = _build_system_prompt(target_clips)

    if transcript.duration_sec > TWO_HOURS_SEC:
        chunks = _chunk_segments(transcript.segments, CHUNK_DURATION_SEC)
        print(
            f"[find_clips] Video > 2h ({transcript.duration_sec:.0f}s); "
            f"splitting into {len(chunks)} chunks..."
        )
        raw_clips: List[ClipCandidate] = []
        for idx, chunk in enumerate(chunks, start=1):
            print(f"[find_clips] Analyzing chunk {idx}/{len(chunks)}...")
            chunk_text = format_transcript_for_llm(chunk)
            raw_clips.extend(
                _call_gemini_with_retry(client, system_prompt, chunk_text, transcript.language)
            )
    else:
        full_text = format_transcript_for_llm(transcript.segments)
        print(f"[find_clips] Sending transcript ({len(transcript.segments)} segments) to {GEMINI_MODEL}...")
        raw_clips = _call_gemini_with_retry(client, system_prompt, full_text, transcript.language)

    final_clips = postprocess_clips(raw_clips, transcript, max_clips=target_clips)
    print(f"[find_clips] Selected {len(final_clips)} clips (from {len(raw_clips)} candidates).")
    return final_clips
