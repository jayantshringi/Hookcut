"""Unit tests for backend/find_clips.py post-checks."""

from backend.find_clips import (
    ClipCandidate,
    _chunk_segments,
    filter_by_duration,
    format_transcript_for_llm,
    postprocess_clips,
    remove_overlaps,
    snap_to_word_boundaries,
)
from backend.transcribe import Transcript, TranscriptSegment, WordTimestamp, _split_words_into_segments


def _make_clip(start: float, end: float, score: int = 80, title: str = "Test Clip") -> ClipCandidate:
    return ClipCandidate(
        start=start,
        end=end,
        title=title,
        hook="Wait until you hear this.",
        reason="Strong hook and payoff.",
        hashtags=["#shorts", "#viral", "#tech", "#ai", "#tips"],
        viral_score=score,
    )


def test_snap_to_word_boundaries_never_splits_words() -> None:
    words = [
        WordTimestamp(text="Hello", start=1.0, end=1.4),
        WordTimestamp(text="world", start=1.6, end=2.0),
        WordTimestamp(text="this", start=2.2, end=2.6),
        WordTimestamp(text="works", start=2.8, end=3.2),
    ]
    # 1.35 is past midpoint of "Hello" (1.2), so it should advance to "world" (1.6)
    # 2.90 is before midpoint of "works" (3.0), so it should pull back to "this" (2.6)
    s, e = snap_to_word_boundaries(1.35, 2.90, words, total_duration=10.0)
    assert 1.4 < s <= 1.6
    assert 2.6 <= e < 2.8


def test_filter_by_duration_drops_out_of_range() -> None:
    clips = [
        _make_clip(0, 29.5, title="Too Short"),
        _make_clip(30, 60.0, title="Exact 30s"),
        _make_clip(70, 160.0, title="Exact 90s"),
        _make_clip(200, 291.0, title="Too Long"),
    ]
    kept = filter_by_duration(clips, min_sec=30.0, max_sec=90.0)
    assert [c.title for c in kept] == ["Exact 30s", "Exact 90s"]


def test_remove_overlaps_keeps_higher_score() -> None:
    clips = [
        _make_clip(10, 50, score=70, title="Lower"),
        _make_clip(35, 80, score=92, title="Higher"),
        _make_clip(80, 120, score=85, title="Adjacent"),
    ]
    kept = remove_overlaps(clips)
    assert [c.title for c in kept] == ["Higher", "Adjacent"]


def test_postprocess_clips_end_to_end() -> None:
    words = [
        WordTimestamp(text=f"w{i}", start=float(i), end=float(i) + 0.8)
        for i in range(120)
    ]
    transcript = Transcript(
        video_id="vid1",
        language="en",
        duration_sec=120.0,
        segments=[TranscriptSegment(start=0.0, end=120.0, text="sample", words=words)],
        words=words,
    )
    raw = [
        _make_clip(5.0, 20.0, score=95, title="Too short"),
        _make_clip(10.0, 55.0, score=88, title="Strong clip"),
        _make_clip(40.0, 85.0, score=75, title="Overlapping weaker"),
        _make_clip(60.0, 105.0, score=82, title="Second valid"),
    ]
    result = postprocess_clips(raw, transcript, max_clips=8)
    assert [c.title for c in result] == ["Strong clip", "Second valid"]
    assert all(30.0 <= (c.end - c.start) <= 90.0 for c in result)


def test_overlapping_chunk_segments_covers_boundaries() -> None:
    segs = [
        TranscriptSegment(start=float(i * 60), end=float(i * 60 + 55), text=f"seg {i}", words=[])
        for i in range(150)  # 2.5 hours
    ]
    chunks = _chunk_segments(segs, chunk_sec=1800, overlap_sec=90)
    assert len(chunks) >= 5
    assert any(1710 <= s.start <= 1799 for s in chunks[0])
    assert any(1710 <= s.start <= 1799 for s in chunks[1])


def test_format_transcript_compacts_short_segments() -> None:
    segs = [
        TranscriptSegment(start=0.0, end=2.0, text="Hello everyone", words=[]),
        TranscriptSegment(start=2.2, end=4.5, text="welcome back today.", words=[]),
        TranscriptSegment(start=20.0, end=23.0, text="New topic starts here.", words=[]),
    ]
    formatted = format_transcript_for_llm(segs)
    lines = formatted.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("[0.00 - 4.50]")


def test_split_words_into_segments_on_punctuation_and_pause() -> None:
    words = [
        WordTimestamp(text="Wait", start=0.0, end=0.3),
        WordTimestamp(text="what?", start=0.4, end=0.8),
        WordTimestamp(text="Next", start=2.0, end=2.3),
        WordTimestamp(text="line", start=2.4, end=2.8),
    ]
    segs = _split_words_into_segments(words)
    assert len(segs) == 2
    assert segs[0].text == "Wait what?"
    assert segs[1].text == "Next line"
