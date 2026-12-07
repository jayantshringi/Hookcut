"""Step 4: Cut accurate clip segments with ffmpeg (re-encoded for frame-accurate cuts)."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger("hookcut.cut")


def find_ffmpeg() -> str:
    """Locate ffmpeg executable on PATH or common Windows WinGet location."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    winget_ffmpeg = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"
    if winget_ffmpeg.exists():
        return str(winget_ffmpeg)
    raise RuntimeError(
        "ffmpeg not found on PATH. Install ffmpeg (e.g. `winget install Gyan.FFmpeg`) and restart your terminal."
    )


def cut_clip(
    video_path: Path,
    start: float,
    end: float,
    output_path: Path,
) -> Path:
    """Cut [start, end] from video_path using ffmpeg re-encoding for frame accuracy."""
    ffmpeg = find_ffmpeg()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    duration = max(0.1, end - start)

    cmd = [
        ffmpeg,
        "-y",
        "-ss",
        f"{start:.3f}",
        "-i",
        str(video_path),
        "-t",
        f"{duration:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    logger.debug("Running ffmpeg cut: %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg cut failed (code {proc.returncode}): {proc.stderr[-500:]}")
    return output_path
