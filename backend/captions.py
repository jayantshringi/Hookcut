"""Step 6: Generate word-by-word ASS subtitles and burn them into 9:16 clips with ffmpeg."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import List, Sequence

from backend.cut import find_ffmpeg
from backend.models import WordTimestamp

logger = logging.getLogger("hookcut.captions")

FONTS_DIR = Path(__file__).resolve().parent / "fonts"
DEFAULT_FONT_NAME = "Noto Sans Devanagari"

# ASS uses &HAABBGGRR& color format
COLOR_WHITE = "&H00FFFFFF&"
COLOR_YELLOW = "&H0047E0FD&"  # #FDE047 (from Clean Minimal preset)
COLOR_OUTLINE = "&H0009090B&"
COLOR_SHADOW = "&H99000000&"


def _format_ass_time(seconds: float) -> str:
    sec = max(0.0, seconds)
    hours = int(sec // 3600)
    minutes = int((sec % 3600) // 60)
    rem = sec % 60
    whole_sec = int(rem)
    centisec = int(round((rem - whole_sec) * 100))
    if centisec >= 100:
        whole_sec += 1
        centisec = 0
    return f"{hours}:{minutes:02d}:{whole_sec:02d}.{centisec:02d}"


def _escape_ass_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape Windows drive colons and backslashes for ffmpeg filtergraph arguments."""
    resolved = str(path.resolve()).replace("\\", "/")
    resolved = resolved.replace(":", "\\:")
    resolved = resolved.replace("'", "\\'")
    return resolved


def _group_words_into_cues(
    words: Sequence[WordTimestamp],
    max_words_per_cue: int = 4,
    pause_threshold_sec: float = 0.4,
) -> List[List[WordTimestamp]]:
    cues: List[List[WordTimestamp]] = []
    current: List[WordTimestamp] = []

    for w in words:
        if current:
            gap = w.start - current[-1].end
            prev_text = current[-1].text.strip()
            ends_sentence = prev_text.endswith((".", "!", "?", "।"))
            if len(current) >= max_words_per_cue or gap > pause_threshold_sec or ends_sentence:
                cues.append(current)
                current = []
        current.append(w)

    if current:
        cues.append(current)
    return cues


def extract_clip_words(
    all_words: Sequence[WordTimestamp],
    clip_start: float,
    clip_end: float,
) -> List[WordTimestamp]:
    """Extract words falling inside [clip_start, clip_end] with clip-relative timestamps."""
    clip_dur = max(0.1, clip_end - clip_start)
    rel_words: List[WordTimestamp] = []
    for w in all_words:
        if w.end <= clip_start or w.start >= clip_end:
            continue
        rel_s = max(0.0, w.start - clip_start)
        rel_e = min(clip_dur, max(rel_s + 0.05, w.end - clip_start))
        rel_words.append(WordTimestamp(text=w.text, start=rel_s, end=rel_e))
    return rel_words


def generate_ass_subtitles(
    words: Sequence[WordTimestamp],
    ass_path: Path,
    font_name: str = DEFAULT_FONT_NAME,
    play_res_x: int = 1080,
    play_res_y: int = 1920,
) -> Path:
    """Write an ASS subtitle file with word-by-word yellow active highlighting."""
    # Safe margins: ~8% horizontal, ~19% bottom (from src/captions/presets.ts)
    margin_lr = int(play_res_x * 0.08)
    margin_v = int(play_res_y * 0.19)
    font_size = 76

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {play_res_x}\n"
        f"PlayResY: {play_res_y}\n"
        "WrapStyle: 1\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font_name},{font_size},{COLOR_WHITE},{COLOR_YELLOW},{COLOR_OUTLINE},{COLOR_SHADOW},"
        f"-1,0,0,0,100,100,0,0,1,5,2,2,{margin_lr},{margin_lr},{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    cues = _group_words_into_cues(words)
    events: List[str] = []

    for cue in cues:
        for idx, active_word in enumerate(cue):
            ev_start = active_word.start
            if idx + 1 < len(cue):
                ev_end = max(active_word.end, cue[idx + 1].start)
            else:
                ev_end = active_word.end

            parts: List[str] = []
            for j, w in enumerate(cue):
                token = _escape_ass_text(w.text.strip())
                if not token:
                    continue
                if j == idx:
                    parts.append(f"{{\\c{COLOR_YELLOW}}}{token}{{\\c{COLOR_WHITE}}}")
                else:
                    parts.append(token)

            line_text = " ".join(parts)
            if line_text:
                events.append(
                    f"Dialogue: 0,{_format_ass_time(ev_start)},{_format_ass_time(ev_end)},Default,,0,0,0,,{line_text}"
                )

    ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8-sig")
    return ass_path


def burn_captions(
    video_path: Path,
    ass_path: Path,
    output_path: Path,
    fonts_dir: Path = FONTS_DIR,
) -> Path:
    """Burn ASS subtitles into video_path using ffmpeg."""
    ffmpeg = find_ffmpeg()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    ass_escaped = _escape_ffmpeg_filter_path(ass_path)
    if fonts_dir.exists() and any(fonts_dir.glob("*.ttf")):
        fonts_escaped = _escape_ffmpeg_filter_path(fonts_dir)
        vf = f"ass='{ass_escaped}':fontsdir='{fonts_escaped}'"
    else:
        vf = f"ass='{ass_escaped}'"

    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "19",
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    logger.debug("Running ffmpeg caption burn: %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg caption burn failed (code {proc.returncode}): {proc.stderr[-500:]}")
    return output_path
