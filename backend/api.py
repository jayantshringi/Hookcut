"""FastAPI backend server for Hookcut (Step 3 + optimizations)."""

from __future__ import annotations

import json
import logging
import os
import queue
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.captions import (
    CAPTION_STYLES,
    extract_clip_words,
    generate_ass_subtitles,
    has_devanagari,
    transliterate_clips_words_to_roman,
)
from backend.cut import find_ffmpeg
from backend.download import download_video
from backend.export import (
    build_clip_metadata_entry,
    export_clip_file,
    get_video_output_dir,
    write_metadata,
)
from backend.find_clips import find_clips
from backend.reframe import get_face_detector, render_vertical_clip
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


class ConfigUpdateRequest(BaseModel):
    gemini_api_key: str = Field(..., min_length=10)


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

    t_total_start = time.perf_counter()
    timings: Dict[str, float] = {}

    try:
        t0 = time.perf_counter()
        _update_job(job_id, status="running", step="Downloading video", percent=10)
        dl = download_video(req["url"], insecure=bool(req.get("insecure", False)))
        timings["download_sec"] = round(time.perf_counter() - t0, 2)
        _update_job(job_id, video_title=dl.title, step="Transcribing audio", percent=25, timings=dict(timings))
        if _is_cancelled(job_id):
            _update_job(job_id, status="cancelled", step="Cancelled")
            return

        t0 = time.perf_counter()
        lang_arg = req.get("language") or "auto"
        transcript = transcribe_video(
            dl.video_path,
            video_id=dl.video_id,
            cache_dir=dl.cache_dir,
            model_size=req.get("model", "small"),
            language=lang_arg,
        )
        timings["transcribe_sec"] = round(time.perf_counter() - t0, 2)
        _update_job(job_id, language=transcript.language, step="Finding viral clips", percent=45, timings=dict(timings))
        if _is_cancelled(job_id):
            _update_job(job_id, status="cancelled", step="Cancelled")
            return

        t0 = time.perf_counter()
        clips = find_clips(transcript, target_clips=int(req.get("clips", 8)))
        timings["gemini_sec"] = round(time.perf_counter() - t0, 2)
        if not clips:
            raise RuntimeError("No valid 30-90s clips were found in this video.")

        resolved_script = req.get("caption_script", "auto")
        if resolved_script == "auto":
            resolved_script = "roman" if (transcript.language == "hi" or has_devanagari(transcript.words)) else "native"
        style_id = req.get("caption_style", "clean-minimal")
        if style_id not in CAPTION_STYLES:
            style_id = "clean-minimal"

        per_clip_words = [extract_clip_words(transcript.words, c.start, c.end) for c in clips]
        if resolved_script == "roman" and any(has_devanagari(cw) for cw in per_clip_words):
            _update_job(job_id, step="Transliterating captions to Roman Hinglish", percent=48)
            per_clip_words = transliterate_clips_words_to_roman(per_clip_words)

        out_dir = get_video_output_dir(dl.title)
        exported_entries: List[Dict[str, Any]] = []
        entries_lock = threading.Lock()
        t_render_start = time.perf_counter()
        get_face_detector()

        total = len(clips)
        completed_count = 0

        def _render_one_api(idx: int, clip: Any, clip_words: Any, work_dir: Path) -> None:
            nonlocal completed_count
            if _is_cancelled(job_id):
                return
            try:
                ass_path = None
                if clip_words:
                    ass_path = work_dir / f"subs_{idx:02d}.ass"
                    generate_ass_subtitles(clip_words, ass_path, style_id=style_id)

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
                entry = build_clip_metadata_entry(clip, dest_path.name, idx)
                with entries_lock:
                    exported_entries.append(entry)
                    exported_entries.sort(key=lambda e: int(e["index"]))
                    completed_count += 1
                    pct = 50 + int((completed_count / max(1, total)) * 45)
                    _update_job(
                        job_id,
                        step=f"Rendered {completed_count}/{total} clips",
                        percent=pct,
                        clips=list(exported_entries),
                        output_dir=str(out_dir),
                        timings=dict(timings),
                    )
            except Exception as exc:
                logger.error("Job %s clip %d failed: %s", job_id, idx, exc)

        _update_job(job_id, step=f"Rendering {total} clips (parallel)...", percent=52, timings=dict(timings))
        with tempfile.TemporaryDirectory(prefix="hookcut_api_") as work_str:
            work_dir = Path(work_str)
            with ThreadPoolExecutor(max_workers=2) as pool:
                futs = [
                    pool.submit(_render_one_api, idx, clip, clip_words, work_dir)
                    for idx, (clip, clip_words) in enumerate(zip(clips, per_clip_words), start=1)
                ]
                for fut in as_completed(futs):
                    fut.result()

        if _is_cancelled(job_id):
            _update_job(job_id, status="cancelled", step="Cancelled")
            return

        if not exported_entries:
            raise RuntimeError("All candidate clips failed during processing.")

        timings["render_sec"] = round(time.perf_counter() - t_render_start, 2)
        timings["total_sec"] = round(time.perf_counter() - t_total_start, 2)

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
            timings=timings,
        )
    except Exception as exc:
        logger.exception("Job %s failed", job_id)
        _update_job(job_id, status="failed", step="Failed", error=str(exc), timings=timings)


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


@app.post("/api/config")
def update_config(req: ConfigUpdateRequest) -> Dict[str, Any]:
    key = req.gemini_api_key.strip()
    if not key or key == "your_gemini_api_key_here":
        raise HTTPException(status_code=400, detail="Please enter a valid Gemini API key.")

    os.environ["GEMINI_API_KEY"] = key
    env_path = Path(".env")
    lines: List[str] = []
    if env_path.exists():
        lines = [
            ln for ln in env_path.read_text(encoding="utf-8").splitlines()
            if not ln.startswith("GEMINI_API_KEY=")
        ]
    lines.append(f"GEMINI_API_KEY={key}")
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return health()


@app.get("/api/jobs")
def list_jobs(limit: int = 12) -> List[Dict[str, Any]]:
    with _jobs_lock:
        items = [
            {k: v for k, v in job.items() if k != "request"}
            for job in _jobs.values()
        ]
    items.sort(key=lambda j: j.get("created_at") or "", reverse=True)
    return items[: max(1, min(50, limit))]


@app.post("/api/jobs")
def create_job(req: CreateJobRequest) -> Dict[str, str]:
    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "queued",
        "step": "Queued",
        "percent": 0,
        "video_title": None,
        "language": None,
        "output_dir": None,
        "error": None,
        "timings": {},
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


_DIST_DIR = Path("dist")
if _DIST_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(_DIST_DIR), html=True), name="frontend")
