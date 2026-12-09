"""Step 6: Generate word-by-word ASS subtitles and burn them into 9:16 clips with ffmpeg."""

from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from google import genai
from google.genai import types
from pydantic import BaseModel

from backend.cut import find_ffmpeg
from backend.models import WordTimestamp

logger = logging.getLogger("hookcut.captions")

FONTS_DIR = Path(__file__).resolve().parent / "fonts"
DEFAULT_FONT_NAME = "Noto Sans Devanagari"

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

# ASS uses &HAABBGGRR& color format
COLOR_WHITE = "&H00FFFFFF&"
COLOR_YELLOW = "&H0047E0FD&"  # #FDE047 (from Clean Minimal preset)
COLOR_OUTLINE = "&H0009090B&"
COLOR_SHADOW = "&H99000000&"

# Ported from src/captions/presets.ts (ASS BGR hex colors)
CAPTION_STYLES: Dict[str, Dict[str, object]] = {
    "clean-minimal": {"primary": "&H00FAFAFA&", "active": "&H0047E0FD&", "outline": "&H0018181B&", "uppercase": False, "words_per_cue": 4},
    "bold-amber": {"primary": "&H00FFFFFF&", "active": "&H000B9EF5&", "outline": "&H0009090B&", "uppercase": True, "words_per_cue": 3},
    "neon-pill": {"primary": "&H00FCFAF8&", "active": "&H00EED322&", "outline": "&H00170602&", "uppercase": False, "words_per_cue": 4},
    "kinetic-pop": {"primary": "&H00FFFFFF&", "active": "&H008571FB&", "outline": "&H00000000&", "uppercase": True, "words_per_cue": 2},
    "studio-box": {"primary": "&H00F5F4F4&", "active": "&H0099D334&", "outline": "&H0009090B&", "uppercase": False, "words_per_cue": 4},
    "editorial-mono": {"primary": "&H00FFFFFF&", "active": "&H0047E0FD&", "outline": "&H0009090B&", "uppercase": True, "words_per_cue": 3},
}


class _TransliteratedList(BaseModel):
    words: List[str]


def has_devanagari(words: Sequence[WordTimestamp]) -> bool:
    return any(_DEVANAGARI_RE.search(w.text) for w in words)


def transliterate_clips_words_to_roman(
    clips_words: Sequence[Sequence[WordTimestamp]],
    api_key: Optional[str] = None,
) -> List[List[WordTimestamp]]:
    """Batch-transliterate multiple clips' Devanagari words 1:1 into Roman Hinglish."""
    flat: List[WordTimestamp] = []
    lengths: List[int] = []
    for cw in clips_words:
        lengths.append(len(cw))
        flat.extend(cw)

    if not flat or not has_devanagari(flat):
        return [list(cw) for cw in clips_words]

    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        logger.warning("GEMINI_API_KEY missing; keeping native Devanagari captions.")
        return [list(cw) for cw in clips_words]

    client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=45_000))
    models = [
        os.getenv("GEMINI_MODEL", "gemini-3.5-flash"),
        "gemini-3.5-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.7-flash",
    ]
    out_flat: List[WordTimestamp] = []
    batch_size = 240

    for start_i in range(0, len(flat), batch_size):
        batch = flat[start_i : start_i + batch_size]
        raw_list = [w.text for w in batch]
        prompt = (
            f"Transliterate each of the {len(raw_list)} items below into natural Roman Hinglish "
            "(keep English words, numbers, and trailing punctuation as-is). "
            f"You MUST return a JSON object with 'words' having EXACTLY {len(raw_list)} strings in the same order.\n\n"
            + "\n".join(f"{idx}: {txt}" for idx, txt in enumerate(raw_list))
        )
        translated: Optional[List[str]] = None
        for m in dict.fromkeys(models):
            try:
                resp = client.models.generate_content(
                    model=m,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.1,
                        response_mime_type="application/json",
                        response_schema=_TransliteratedList,
                    ),
                )
                parsed = resp.parsed
                cand = (
                    parsed.words
                    if isinstance(parsed, _TransliteratedList)
                    else _TransliteratedList.model_validate_json(resp.text).words
                )
                if len(cand) == len(batch):
                    translated = cand
                    break
            except Exception as exc:
                logger.debug("Roman transliteration attempt failed on %s: %s", m, exc)

        if translated is None:
            logger.warning("Roman transliteration alignment failed for batch; keeping native text.")
            out_flat.extend(batch)
        else:
            for orig, rom in zip(batch, translated):
                out_flat.append(
                    WordTimestamp(
                        text=rom.strip() or orig.text,
                        start=orig.start,
                        end=orig.end,
                        probability=orig.probability,
                    )
                )

    result: List[List[WordTimestamp]] = []
    cursor = 0
    for ln in lengths:
        result.append(out_flat[cursor : cursor + ln])
        cursor += ln
    return result


def transliterate_words_to_roman(
    words: Sequence[WordTimestamp],
    api_key: Optional[str] = None,
) -> List[WordTimestamp]:
    """Transliterate Devanagari words 1:1 into Roman Hinglish while preserving timestamps."""
    return transliterate_clips_words_to_roman([words], api_key=api_key)[0]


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
    style_id: str = "clean-minimal",
    play_res_x: int = 1080,
    play_res_y: int = 1920,
) -> Path:
    """Write an ASS subtitle file with word-by-word active highlighting."""
    style = CAPTION_STYLES.get(style_id, CAPTION_STYLES["clean-minimal"])
    primary_col = str(style["primary"])
    active_col = str(style["active"])
    outline_col = str(style["outline"])
    uppercase = bool(style["uppercase"])
    words_per_cue = int(style["words_per_cue"])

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
        f"Style: Default,{font_name},{font_size},{primary_col},{active_col},{outline_col},{COLOR_SHADOW},"
        f"-1,0,0,0,100,100,0,0,1,5,2,2,{margin_lr},{margin_lr},{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    cues = _group_words_into_cues(words, max_words_per_cue=words_per_cue)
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
                raw_tok = w.text.strip()
                if uppercase:
                    raw_tok = raw_tok.upper()
                token = _escape_ass_text(raw_tok)
                if not token:
                    continue
                if j == idx:
                    parts.append(f"{{\\c{active_col}}}{token}{{\\c{primary_col}}}")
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


def build_ass_filter(ass_path: Path, fonts_dir: Path = FONTS_DIR) -> str:
    """Build an ffmpeg -vf ass=... filter string with Windows-safe path escaping."""
    ass_escaped = _escape_ffmpeg_filter_path(ass_path)
    if fonts_dir.exists() and any(fonts_dir.glob("*.ttf")):
        fonts_escaped = _escape_ffmpeg_filter_path(fonts_dir)
        return f"ass='{ass_escaped}':fontsdir='{fonts_escaped}'"
    return f"ass='{ass_escaped}'"


def burn_captions(
    video_path: Path,
    ass_path: Path,
    output_path: Path,
    fonts_dir: Path = FONTS_DIR,
) -> Path:
    """Burn ASS subtitles into video_path using ffmpeg."""
    ffmpeg = find_ffmpeg()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    vf = build_ass_filter(ass_path, fonts_dir=fonts_dir)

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
