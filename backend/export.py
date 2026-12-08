"""Step 7: Export final clips and metadata.json to output/<video_title>/."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List

from backend.find_clips import ClipCandidate

OUTPUT_ROOT = Path("output")


def sanitize_title(title: str) -> str:
    """Convert a video title into a safe directory name."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned[:80] or "untitled_video"


def get_video_output_dir(video_title: str, output_root: Path = OUTPUT_ROOT) -> Path:
    out_dir = output_root / sanitize_title(video_title)
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def export_clip_file(src_mp4: Path, out_dir: Path, clip_index: int) -> Path:
    """Move or copy finished clip MP4 into output/<video_title>/clip_XX.mp4."""
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"clip_{clip_index:02d}.mp4"
    shutil.copy2(src_mp4, dest)
    return dest


def write_metadata(
    out_dir: Path,
    video_title: str,
    youtube_url: str,
    language: str,
    exported_clips: List[Dict[str, Any]],
) -> Path:
    """Write metadata.json summarizing all exported clips."""
    meta_path = out_dir / "metadata.json"
    payload = {
        "video_title": video_title,
        "youtube_url": youtube_url,
        "language": language,
        "clip_count": len(exported_clips),
        "clips": exported_clips,
    }
    meta_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return meta_path


def build_clip_metadata_entry(
    clip: ClipCandidate,
    clip_filename: str,
    clip_index: int,
) -> Dict[str, Any]:
    return {
        "index": clip_index,
        "file": clip_filename,
        "title": clip.title,
        "hook": clip.hook,
        "reason": clip.reason,
        "hashtags": clip.hashtags,
        "viral_score": clip.viral_score,
        "start": clip.start,
        "end": clip.end,
        "duration": round(clip.end - clip.start, 2),
    }
