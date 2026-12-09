# Changelog

All notable changes to Hookcut will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-09

### Added
- **Python Backend (`backend/`)**: Complete local YouTube-to-Shorts pipeline (`download.py`, `transcribe.py`, `find_clips.py`, `cut.py`, `reframe.py`, `captions.py`, `export.py`, `main.py`).
- **YouTube Downloading (`yt-dlp`)**: `<=1080p` MP4 + audio downloading with disk caching (`cache/<video_id>/`), `truststore` SSL integration, `--insecure` flag, `--cookies-from-browser` support, chunked resume retries, and audio-only `--dry-run`.
- **Fast Multilingual Transcription (`faster-whisper`)**: `BatchedInferencePipeline` with word-level timestamps, auto language detection (English, Hindi, Hinglish), disk JSON caching, runtime NVIDIA CUDA DLL registration (`nvidia-cublas-cu12` / `nvidia-cudnn-cu12`), and automatic CPU `int8` fallback.
- **Gemini Highlight Selection (`google-genai`)**: Structured Pydantic clip selection with automatic Flash model fallback, 35s HTTP timeout, word-boundary snapping, 30–90s duration filtering, overlap removal, and parallel overlapping 30-minute chunking for 2–3 hour podcasts.
- **Single-Pass 9:16 Reframing & Captions**: Fused cut + MediaPipe Tasks `FaceDetector` (`blaze_face_short_range.tflite`) smoothing + `blurred-background` wide-shot mode + `-14 LUFS` loudness normalization + ASS word-by-word highlighted captions supporting both Roman Hinglish (`--caption-script roman`) and Devanagari (`--caption-script native` with bundled `NotoSansDevanagari-Bold.ttf`).
- **FastAPI Server & React UI (`backend/api.py`, `src/App.tsx`)**: Job queue with persisted state (`cache/jobs/`), HTTP `206` range-request MP4 streaming, recent jobs switcher, in-app `GEMINI_API_KEY` setup (`POST /api/config`), and `npm run dev` launching both `uvicorn` and `vite`.
- **1-Click Launchers**: `setup_and_run.bat` (Windows) and `setup_and_run.sh` (macOS/Linux) for zero-config first-run setup.

### Removed
- **Browser-Only Pipeline (`0.1.x`)**: Removed client-side Web Workers (`src/workers/`), `whisper-tiny.en` / `Qwen2.5-0.5B` in-browser inference, `ffmpeg.wasm`, Mediabunny browser muxing, `worker/` Cloudflare Worker, `vercel-bridge/` Node YouTube proxy, browser scoring configs/prompts (`config/scoring.json`, `prompts/rerank_v1.md`), `fixtures/`, `docs/MODELS.md`, Vitest/Playwright browser tests, and 131 unused npm dependencies.

## [0.1.1] - 2026-11-25

### Changed
- Rebranded project (`hookcut`) and legacy browser-only UI copy to **Hookcut** *(browser-only pipeline removed in `0.2.0`)*.

## [0.1.0] - 2026-11-25

### Added
- Initial browser-only static SPA release *(removed in `0.2.0`)*.
