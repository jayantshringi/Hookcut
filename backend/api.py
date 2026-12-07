"""FastAPI backend server for Hookcut (Step 3)."""

from __future__ import annotations

import json
import logging
import os
import queue
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.captions import (
    CAPTION_STYLES,
    burn_captions,
    extract_clip_words,
    generate_ass_subtitles,
    has_devanagari,
    transliterate_words_to_roman,
)
from backend.cut import cut_clip, find_ffmpeg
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

load_dotenv()
logger = logging.getLogger("hookcut.api")

JOBS_DIR = Path("cache") / "jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Hookcut API", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CreateJobRequest(BaseModel):
    url: str
    clips: int = Field(default=8, ge=1, le=10)
    language: str = Field(default="auto")
    model: str = Field(default="small")
    caption_script: str = Field(default="auto")
    caption_style: str = Field(default="clean-minimal")
    insecure: bool = Field(default=False)


_jobs_lock = threading.Lock()
_jobs: Dict[str, Dict[str, Any]] = {}
_cancel_events: Dict[str, threading.Event] = {}
_job_queue: queue.Queue[str] = queue.Queue()


def _persist_job(job: Dict[str, Any]) -> None:
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    path = JOBS_DIR / f"{job['job_id']}.json"
    path.write_text(json.dumps(job, indent=2, ensure_ascii=False), encoding="utf-8")


def _load_persisted_jobs() -> None:
    if not JOBS_DIR.exists():
        return
    for p in JOBS_DIR.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if data.get("status") in {"queued", "running"}:
                data["status"] = "failed"
                data["error"] = "Server restarted before job completed."
                _persist_job(data)
            _jobs[data["job_id"]] = data
        except Exception:
            continue


def _update_job(job_id: str, **fields: Any) -> Dict[str, Any]:
    with _jobs_lock:
        job = _jobs[job_id]
        job.update(fields)
        _persist_job(job)
        return dict(job)


def _is_cancelled(job_id: str) -> bool:
    ev = _cancel_events.get(job_id)
    return bool(ev and ev.is_set())


def _run_job(job_id: str) -> None:
    with _jobs_lock:
        job = dict(_jobs[job_id])
    req = job["request"]
    if _is_cancelled(job_id):
        _update_job(job_id, status="cancelled", step="Cancelled", percent=0)
        return

    try:
        _update_job(job_id, status="running", step="Downloading video", percent=10)
        dl = download_video(req["url"], insecure=bool(req.get("insecure", False)))
        _update_job(job_id, video_title=dl.title, step="Transcribing audio", percent=25)
        if _is_cancelled(job_id):
            _update_job(job_id, status="cancelled", step="Cancelled")
            return

        lang_arg = req.get("language") or "auto"
        transcript = transcribe_video(
            dl.video_path,
            video_id=dl.video_id,
            cache_dir=dl.cache_dir,
            model_size=req.get("model", "small"),
            language=lang_arg,
        )
        _update_job(job_id, language=transcript.language, step="Finding viral clips", percent=45)
        if _is_cancelled(job_id):
            _update_job(job_id, status="cancelled", step="Cancelled")
            return

        clips = find_clips(transcript, target_clips=int(req.get("clips", 8)))
        if not clips:
            raise RuntimeError("No valid 30-90s clips were found in this video.")

        resolved_script = req.get("caption_script", "auto")
        if resolved_script == "auto":
            resolved_script = "roman" if (transcript.language == "hi" or has_devanagari(transcript.words)) else "native"
        style_id = req.get("caption_style", "clean-minimal")
        if style_id not in CAPTION_STYLES:
            style_id = "clean-minimal"

        out_dir = get_video_output_dir(dl.title)
        exported_entries: List[Dict[str, Any]] = []

        with tempfile.TemporaryDirectory(prefix="hookcut_api_") as work_str:
            work_dir = Path(work_str)
            total = len(clips)
            for idx, clip in enumerate(clips, start=1):
                if _is_cancelled(job_id):
                    _update_job(job_id, status="cancelled", step="Cancelled")
                    return
                pct = 50 + int(((idx - 1) / max(1, total)) * 45)
                _update_job(
                    job_id,
                    step=f"Rendering clip {idx}/{total}: {clip.title[:36]}",
                    percent=pct,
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
                        if resolved_script == "roman" and has_devanagari(clip_words):
                            clip_words = transliterate_words_to_roman(clip_words)
                        generate_ass_subtitles(clip_words, ass_path, style_id=style_id)
                        burn_captions(reframed, ass_path, captioned)
                        final_src = captioned
                    else:
                        final_src = reframed

                    dest_path = export_clip_file(final_src, out_dir, idx)
                    entry = build_clip_metadata_entry(clip, dest_path.name, idx)
                    exported_entries.append(entry)
                    _update_job(job_id, clips=list(exported_entries), output_dir=str(out_dir))
                except Exception as exc:
                    logger.error("Job %s clip %d failed: %s", job_id, idx, exc)

        if not exported_entries:
            raise RuntimeError("All candidate clips failed during processing.")

        write_metadata(
            out_dir=out_dir,
            video_title=dl.title,
            youtube_url=req["url"],
            language=transcript.language,
            exported_clips=exported_entries,
        )
        _update_job(
            job_id,
            status="completed",
            step="Done",
            percent=100,
            clips=exported_entries,
            output_dir=str(out_dir),
        )
    except Exception as exc:
        logger.exception("Job %s failed", job_id)
        _update_job(job_id, status="failed", step="Failed", error=str(exc))


def _worker_loop() -> None:
    while True:
        job_id = _job_queue.get()
        try:
            _run_job(job_id)
        finally:
            _job_queue.task_done()


_load_persisted_jobs()
_worker_thread = threading.Thread(target=_worker_loop, daemon=True, name="hookcut-worker")
_worker_thread.start()


@app.get("/api/health")
def health() -> Dict[str, Any]:
    ffmpeg_ok = True
    ffmpeg_err = None
    try:
        find_ffmpeg()
    except Exception as exc:
        ffmpeg_ok = False
        ffmpeg_err = str(exc)

    gemini_ok = bool(os.getenv("GEMINI_API_KEY"))
    return {
        "ok": ffmpeg_ok and gemini_ok,
        "ffmpeg": ffmpeg_ok,
        "ffmpeg_error": ffmpeg_err,
        "gemini_api_key": gemini_ok,
    }


@app.post("/api/jobs")
def create_job(req: CreateJobRequest) -> Dict[str, str]:
    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "status": "queued",
        "step": "Queued",
        "percent": 0,
        "video_title": None,
        "language": None,
        "output_dir": None,
        "error": None,
        "clips": [],
        "request": req.model_dump(),
    }
    with _jobs_lock:
        _jobs[job_id] = job
        _cancel_events[job_id] = threading.Event()
        _persist_job(job)
    _job_queue.put(job_id)
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> Dict[str, Any]:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return {k: v for k, v in job.items() if k != "request"}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> Dict[str, str]:
    with _jobs_lock:
        if job_id not in _jobs:
            raise HTTPException(status_code=404, detail="Job not found")
        ev = _cancel_events.get(job_id)
        if ev:
            ev.set()
        if _jobs[job_id]["status"] == "queued":
            _jobs[job_id]["status"] = "cancelled"
            _jobs[job_id]["step"] = "Cancelled"
            _persist_job(_jobs[job_id])
    return {"status": "cancelling"}


@app.get("/api/clips/{job_id}/{clip_num}")
def get_clip(job_id: str, clip_num: int) -> FileResponse:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        out_dir_str = job.get("output_dir")
    if not out_dir_str:
        raise HTTPException(status_code=404, detail="Clips not ready yet")
    clip_path = Path(out_dir_str) / f"clip_{clip_num:02d}.mp4"
    if not clip_path.exists():
        raise HTTPException(status_code=404, detail="Clip file not found")
    return FileResponse(
        path=clip_path,
        media_type="video/mp4",
        filename=clip_path.name,
    )
