"""Hookcut CLI entry point: python -m backend.main <youtube_url> [--clips 8] [--model small]"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

from backend.captions import burn_captions, extract_clip_words, generate_ass_subtitles
from backend.cut import cut_clip
from backend.download import download_video
from backend.export import (
    build_clip_metadata_entry,
    export_clip_file,
    get_video_output_dir,
    write_metadata,
)
from backend.find_clips import find_clips
from backend.reframe import reframe_to_vertical
from backend.transcribe import transcribe_video

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("hookcut")


def run_pipeline(
    url: str,
    num_clips: int = 8,
    whisper_model: str = "small",
    language: Optional[str] = None,
    cookies_from_browser: Optional[str] = None,
) -> Path:
    """Run the full 7-step YouTube-to-Shorts pipeline and return the output directory."""
    load_dotenv()

    logger.info("[1/7] Downloading video from YouTube...")
    dl = download_video(url, cookies_from_browser=cookies_from_browser)
    logger.info("Downloaded: %s (%.1fs)", dl.title, dl.duration_sec)

    logger.info("[2/7] Transcribing with faster-whisper (model=%s, language=%s)...", whisper_model, language or "auto")
    transcript = transcribe_video(
        dl.video_path,
        video_id=dl.video_id,
        cache_dir=dl.cache_dir,
        model_size=whisper_model,
        language=language or "auto",
    )
    logger.info(
        "Transcript ready: %d segments, %d words, language=%s",
        len(transcript.segments),
        len(transcript.words),
        transcript.language,
    )

    logger.info("[3/7] Finding up to %d viral clips with Gemini...", num_clips)
    clips = find_clips(transcript, target_clips=num_clips)
    if not clips:
        raise RuntimeError("No valid 30-90s clips were found in this video.")

    out_dir = get_video_output_dir(dl.title)
    exported_entries: List[Dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="hookcut_work_") as work_str:
        work_dir = Path(work_str)

        for idx, clip in enumerate(clips, start=1):
            dur = clip.end - clip.start
            logger.info(
                "[4-6/7] Processing clip %d/%d: '%s' (%.1fs–%.1fs, %.1fs, score=%d)",
                idx,
                len(clips),
                clip.title,
                clip.start,
                clip.end,
                dur,
                clip.viral_score,
            )
            try:
                raw_cut = work_dir / f"cut_{idx:02d}.mp4"
                reframed = work_dir / f"reframed_{idx:02d}.mp4"
                ass_path = work_dir / f"subs_{idx:02d}.ass"
                captioned = work_dir / f"captioned_{idx:02d}.mp4"

                cut_clip(dl.video_path, clip.start, clip.end, raw_cut)
                reframe_to_vertical(raw_cut, reframed)

                clip_words = extract_clip_words(transcript.words, clip.start, clip.end)
                if clip_words:
                    generate_ass_subtitles(clip_words, ass_path)
                    burn_captions(reframed, ass_path, captioned)
                    final_src = captioned
                else:
                    logger.warning("No words found for clip %d; exporting without captions", idx)
                    final_src = reframed

                dest_path = export_clip_file(final_src, out_dir, idx)
                exported_entries.append(
                    build_clip_metadata_entry(clip, dest_path.name, idx)
                )
                logger.info("Saved %s", dest_path)
            except Exception as exc:
                logger.error("Clip %d ('%s') failed and will be skipped: %s", idx, clip.title, exc)
                continue

    if not exported_entries:
        raise RuntimeError("All candidate clips failed during processing.")

    meta_path = write_metadata(
        out_dir=out_dir,
        video_title=dl.title,
        youtube_url=url,
        language=transcript.language,
        exported_clips=exported_entries,
    )
    logger.info("[7/7] Export complete: %d clips saved to %s (metadata: %s)", len(exported_entries), out_dir, meta_path)
    return out_dir


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.main",
        description="Hookcut: Turn a YouTube video into 9:16 viral shorts with burned-in captions.",
    )
    parser.add_argument("url", help="YouTube video URL")
    parser.add_argument("--clips", type=int, default=8, help="Target number of clips (5-10, default: 8)")
    parser.add_argument(
        "--model",
        default="small",
        choices=["tiny", "base", "small", "medium", "large-v3"],
        help="faster-whisper model size (default: small)",
    )
    parser.add_argument(
        "--language",
        default=None,
        help="Force Whisper language code (e.g. 'en', 'hi'). Default: auto-detect.",
    )
    parser.add_argument(
        "--cookies-from-browser",
        default=None,
        help="Browser name for yt-dlp cookies if YouTube blocks download (e.g. chrome, edge, firefox).",
    )
    args = parser.parse_args(argv)

    try:
        run_pipeline(
            url=args.url,
            num_clips=max(1, min(10, args.clips)),
            whisper_model=args.model,
            language=args.language,
            cookies_from_browser=args.cookies_from_browser,
        )
        return 0
    except Exception as exc:
        logger.error("Pipeline failed: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
