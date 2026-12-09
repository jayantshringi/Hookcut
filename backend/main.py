"""Hookcut CLI entry point: python -m backend.main <youtube_url> [options]"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

from backend.captions import (
    CAPTION_STYLES,
    extract_clip_words,
    generate_ass_subtitles,
    has_devanagari,
    transliterate_clips_words_to_roman,
)
from backend.download import download_video
from backend.export import (
    build_clip_metadata_entry,
    export_clip_file,
    get_video_output_dir,
    write_metadata,
)
from backend.find_clips import find_clips
from backend.models import ClipCandidate, WordTimestamp
from backend.reframe import get_face_detector, render_vertical_clip
from backend.transcribe import transcribe_video

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("hookcut")


def _fmt_ts(sec: float) -> str:
    m = int(sec // 60)
    s = int(sec % 60)
    return f"{m:02d}:{s:02d}"


def print_summary_table(clips: List[ClipCandidate]) -> None:
    """Print a formatted summary table of selected clips."""
    print("\n" + "=" * 92)
    print(f"{'#':<3} | {'Start - End':<13} | {'Dur':>6} | {'Score':>5} | {'Title'}")
    print("-" * 92)
    for idx, c in enumerate(clips, start=1):
        span = f"{_fmt_ts(c.start)} - {_fmt_ts(c.end)}"
        dur = f"{c.end - c.start:.1f}s"
        print(f"{idx:<3} | {span:<13} | {dur:>6} | {c.viral_score:>5} | {c.title[:54]}")
    print("=" * 92 + "\n")


def run_pipeline(
    url: str,
    num_clips: int = 8,
    whisper_model: str = "small",
    language: Optional[str] = None,
    cookies_from_browser: Optional[str] = None,
    insecure: bool = False,
    caption_script: str = "auto",
    caption_style: str = "clean-minimal",
    dry_run: bool = False,
) -> Optional[Path]:
    """Run the YouTube-to-Shorts pipeline and return the output directory (or None on dry-run)."""
    load_dotenv()
    t_total_start = time.perf_counter()

    t0 = time.perf_counter()
    logger.info("[1/7] Downloading %s from YouTube...", "audio" if dry_run else "video")
    dl = download_video(
        url,
        cookies_from_browser=cookies_from_browser,
        insecure=insecure,
        audio_only=dry_run,
    )
    t_download = time.perf_counter() - t0
    logger.info("Downloaded: %s (%.1fs) in %.1fs", dl.title, dl.duration_sec, t_download)

    t0 = time.perf_counter()
    logger.info(
        "[2/7] Transcribing with faster-whisper (model=%s, language=%s)...",
        whisper_model,
        language or "auto",
    )
    transcript = transcribe_video(
        dl.video_path,
        video_id=dl.video_id,
        cache_dir=dl.cache_dir,
        model_size=whisper_model,
        language=language or "auto",
    )
    t_transcribe = time.perf_counter() - t0
    logger.info(
        "Transcript ready in %.1fs: %d segments, %d words, language=%s",
        t_transcribe,
        len(transcript.segments),
        len(transcript.words),
        transcript.language,
    )

    t0 = time.perf_counter()
    logger.info("[3/7] Finding up to %d viral clips with Gemini...", num_clips)
    clips = find_clips(transcript, target_clips=num_clips)
    t_gemini = time.perf_counter() - t0
    logger.info("Gemini clip selection finished in %.1fs (%d clips).", t_gemini, len(clips))
    if not clips:
        raise RuntimeError("No valid 30-90s clips were found in this video.")

    print_summary_table(clips)

    if dry_run:
        t_total = time.perf_counter() - t_total_start
        logger.info(
            "Dry run complete (total=%.1fs | download=%.1fs, transcribe=%.1fs, gemini=%.1fs).",
            t_total,
            t_download,
            t_transcribe,
            t_gemini,
        )
        return None

    resolved_script = caption_script
    if resolved_script == "auto":
        resolved_script = "roman" if (transcript.language == "hi" or has_devanagari(transcript.words)) else "native"
    logger.info("Caption script: %s (style=%s)", resolved_script, caption_style)

    # Pre-extract words for all clips and batch-transliterate if needed (1 Gemini call instead of N)
    per_clip_words: List[List[WordTimestamp]] = [
        extract_clip_words(transcript.words, c.start, c.end) for c in clips
    ]
    if resolved_script == "roman" and any(has_devanagari(cw) for cw in per_clip_words):
        logger.info("Batch-transliterating captions to Roman Hinglish...")
        per_clip_words = transliterate_clips_words_to_roman(per_clip_words)

    out_dir = get_video_output_dir(dl.title)
    exported_entries: List[Dict[str, Any]] = []
    t_render_start = time.perf_counter()
    get_face_detector()

    def _render_one(idx: int, clip: ClipCandidate, clip_words: List[WordTimestamp], work_dir: Path) -> Optional[Dict[str, Any]]:
        dur = clip.end - clip.start
        logger.info(
            "[4-6/7] Rendering clip %d/%d (1-pass): '%s' (%.1fs–%.1fs, %.1fs, score=%d)",
            idx,
            len(clips),
            clip.title,
            clip.start,
            clip.end,
            dur,
            clip.viral_score,
        )
        try:
            ass_path: Optional[Path] = None
            if clip_words:
                ass_path = work_dir / f"subs_{idx:02d}.ass"
                generate_ass_subtitles(clip_words, ass_path, style_id=caption_style)
            else:
                logger.warning("No words found for clip %d; rendering without captions", idx)

            rendered = work_dir / f"clip_{idx:02d}.mp4"
            render_vertical_clip(
                source_video=dl.video_path,
                start=clip.start,
                end=clip.end,
                output_path=rendered,
                ass_path=ass_path,
                normalize_audio=True,
            )

            dest_path = export_clip_file(rendered, out_dir, idx)
            logger.info("Saved %s", dest_path)
            return build_clip_metadata_entry(clip, dest_path.name, idx)
        except Exception as exc:
            logger.error("Clip %d ('%s') failed and will be skipped: %s", idx, clip.title, exc)
            return None

    with tempfile.TemporaryDirectory(prefix="hookcut_work_") as work_str:
        work_dir = Path(work_str)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [
                pool.submit(_render_one, idx, clip, clip_words, work_dir)
                for idx, (clip, clip_words) in enumerate(zip(clips, per_clip_words), start=1)
            ]
            for fut in as_completed(futs):
                entry = fut.result()
                if entry is not None:
                    exported_entries.append(entry)
    exported_entries.sort(key=lambda e: int(e["index"]))

    if not exported_entries:
        raise RuntimeError("All candidate clips failed during processing.")

    t_render = time.perf_counter() - t_render_start
    meta_path = write_metadata(
        out_dir=out_dir,
        video_title=dl.title,
        youtube_url=url,
        language=transcript.language,
        exported_clips=exported_entries,
    )
    t_total = time.perf_counter() - t_total_start
    logger.info(
        "[7/7] Export complete: %d clips saved to %s (metadata: %s) | "
        "Timings: total=%.1fs (download=%.1fs, transcribe=%.1fs, gemini=%.1fs, render=%.1fs)",
        len(exported_entries),
        out_dir,
        meta_path,
        t_total,
        t_download,
        t_transcribe,
        t_gemini,
        t_render,
    )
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
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable SSL certificate verification in yt-dlp (only use behind an SSL-inspecting proxy).",
    )
    parser.add_argument(
        "--caption-script",
        default="auto",
        choices=["auto", "roman", "native"],
        help="Caption script: 'roman' (Hinglish), 'native' (Devanagari/original), or 'auto' (default: roman for Hindi).",
    )
    parser.add_argument(
        "--style",
        default="clean-minimal",
        choices=list(CAPTION_STYLES.keys()),
        help="Caption style preset (default: clean-minimal).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Stop after Gemini clip selection and print the summary table without rendering.",
    )
    args = parser.parse_args(argv)

    try:
        run_pipeline(
            url=args.url,
            num_clips=max(1, min(10, args.clips)),
            whisper_model=args.model,
            language=args.language,
            cookies_from_browser=args.cookies_from_browser,
            insecure=args.insecure,
            caption_script=args.caption_script,
            caption_style=args.style,
            dry_run=args.dry_run,
        )
        return 0
    except Exception as exc:
        logger.error("Pipeline failed: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
