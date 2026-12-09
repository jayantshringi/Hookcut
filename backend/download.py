"""Step 1: Download YouTube videos via yt-dlp with clear error handling and caching."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yt_dlp

try:
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass

from backend.cut import find_ffmpeg


@dataclass
class DownloadResult:
    video_id: str
    title: str
    duration_sec: float
    video_path: Path
    cache_dir: Path


_YOUTUBE_ID_PATTERNS = [
    re.compile(r"[?&]v=([a-zA-Z0-9_-]{11})"),
    re.compile(r"youtu\.be/([a-zA-Z0-9_-]{11})"),
    re.compile(r"youtube\.com/(?:shorts|live|embed|v)/([a-zA-Z0-9_-]{11})"),
]


def extract_video_id(url: str) -> Optional[str]:
    for pat in _YOUTUBE_ID_PATTERNS:
        m = pat.search(url)
        if m:
            return m.group(1)
    return None


def _classify_ytdlp_error(message: str) -> str:
    lower = message.lower()
    if "private video" in lower:
        return "This YouTube video is private and cannot be downloaded."
    if "sign in to confirm your age" in lower or "age-restricted" in lower:
        return (
            "This video is age-restricted. Try passing --cookies-from-browser chrome "
            "(or edge) while signed into YouTube."
        )
    if "not available in your country" in lower or "geo-restricted" in lower or "blocked it in your country" in lower:
        return "This video is geo-blocked in your region."
    if "sign in to confirm you" in lower or "bot" in lower or "cookies" in lower:
        return (
            "YouTube blocked the automated download. Try passing "
            "--cookies-from-browser chrome (or edge) and ensure yt-dlp is up to date."
        )
    if "video unavailable" in lower or "removed" in lower:
        return "This YouTube video is unavailable or has been removed."
    if "certificate_verify_failed" in lower or "certificate verify failed" in lower or "sslerror" in lower:
        return (
            "SSL certificate verification failed. If you are behind a corporate/TLS proxy, "
            "install its root certificate into the Windows trust store or pass --insecure."
        )
    return f"yt-dlp download failed: {message}"


def _js_runtimes() -> dict:
    return {"node": {}} if shutil.which("node") else {}


def download_video(
    url: str,
    cache_root: Path = Path("cache"),
    cookies_from_browser: Optional[str] = None,
    insecure: bool = False,
    audio_only: bool = False,
) -> DownloadResult:
    """Download <=1080p MP4 + audio (or audio-only for dry-run) into cache/<video_id>/."""
    cache_root.mkdir(parents=True, exist_ok=True)
    guessed_id = extract_video_id(url)

    if guessed_id:
        vid_dir = cache_root / guessed_id
        cached_mp4 = vid_dir / "source.mp4"
        cached_audio = vid_dir / "audio.m4a"
        cached_info = vid_dir / "info.json"
        cached_target = cached_mp4 if cached_mp4.exists() else (cached_audio if audio_only and cached_audio.exists() else None)
        if cached_target and cached_info.exists():
            info = json.loads(cached_info.read_text(encoding="utf-8"))
            print(f"[download] Using cached media: {cached_target}")
            return DownloadResult(
                video_id=guessed_id,
                title=info.get("title", guessed_id),
                duration_sec=float(info.get("duration", 0.0)),
                video_path=cached_target,
                cache_dir=vid_dir,
            )

    probe_opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
    }
    js_rt = _js_runtimes()
    if js_rt:
        probe_opts["js_runtimes"] = js_rt
    if cookies_from_browser:
        probe_opts["cookiesfrombrowser"] = (cookies_from_browser,)
    if insecure:
        probe_opts["nocheckcertificate"] = True

    try:
        with yt_dlp.YoutubeDL(probe_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        raise RuntimeError(_classify_ytdlp_error(str(exc))) from exc

    video_id = str(info.get("id") or guessed_id or "video")
    title = str(info.get("title") or video_id)
    duration_sec = float(info.get("duration") or 0.0)

    vid_dir = cache_root / video_id
    vid_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = vid_dir / "source.mp4"
    out_audio = vid_dir / "audio.m4a"
    info_path = vid_dir / "info.json"

    cached_target = out_mp4 if out_mp4.exists() else (out_audio if audio_only and out_audio.exists() else None)
    if cached_target:
        info_path.write_text(
            json.dumps({"id": video_id, "title": title, "duration": duration_sec}, indent=2),
            encoding="utf-8",
        )
        print(f"[download] Using cached media: {cached_target}")
        return DownloadResult(
            video_id=video_id,
            title=title,
            duration_sec=duration_sec,
            video_path=cached_target,
            cache_dir=vid_dir,
        )

    if audio_only:
        fmt = "ba[ext=m4a]/ba/b"
        outtmpl = str(vid_dir / "audio.%(ext)s")
    else:
        fmt = "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b"
        outtmpl = str(vid_dir / "source.%(ext)s")

    dl_opts: dict = {
        "format": fmt,
        "outtmpl": outtmpl,
        "ffmpeg_location": str(Path(find_ffmpeg()).parent),
        "noplaylist": True,
        "quiet": False,
        "no_warnings": True,
        "retries": 10,
        "fragment_retries": 10,
        "concurrent_fragment_downloads": 8,
        "continuedl": True,
        "socket_timeout": 30,
        "http_chunk_size": 10 * 1024 * 1024,
    }
    if not audio_only:
        dl_opts["merge_output_format"] = "mp4"
    if js_rt:
        dl_opts["js_runtimes"] = js_rt
    if insecure:
        dl_opts["nocheckcertificate"] = True
    if cookies_from_browser:
        dl_opts["cookiesfrombrowser"] = (cookies_from_browser,)

    print(f"[download] Downloading {'audio' if audio_only else 'video (<=1080p)'} for '{title}' ({duration_sec:.0f}s)...")
    for attempt in range(1, 4):
        try:
            with yt_dlp.YoutubeDL(dl_opts) as ydl:
                ydl.download([url])
            break
        except yt_dlp.utils.DownloadError as exc:
            msg = str(exc)
            is_transient = "bytes read" in msg.lower() or "timed out" in msg.lower() or "connection" in msg.lower()
            if is_transient and attempt < 3:
                print(f"[download] Transient network drop (attempt {attempt}/3), resuming...")
                continue
            raise RuntimeError(_classify_ytdlp_error(msg)) from exc

    target_file = out_audio if audio_only else out_mp4
    if not target_file.exists():
        prefix = "audio.*" if audio_only else "source.*"
        exts = {".m4a", ".webm", ".opus", ".mp3"} if audio_only else {".mp4", ".mkv", ".webm"}
        candidates = sorted(vid_dir.glob(prefix))
        media_files = [p for p in candidates if p.suffix.lower() in exts]
        if not media_files:
            raise RuntimeError("Download completed, but no output media file was found.")
        target_file = media_files[0]

    info_path.write_text(
        json.dumps({"id": video_id, "title": title, "duration": duration_sec}, indent=2),
        encoding="utf-8",
    )
    print(f"[download] Saved to {target_file}")
    return DownloadResult(
        video_id=video_id,
        title=title,
        duration_sec=duration_sec,
        video_path=target_file,
        cache_dir=vid_dir,
    )
