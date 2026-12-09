# Hookcut Repository Audit (Step 0)

## 1. What Exists

Hookcut (`v0.1.1`) is currently a browser-only React + Vite + TypeScript + Tailwind SPA that runs the entire video-to-shorts pipeline in Web Workers:

- **Ingestion (`src/media/`, `worker/`, `vercel-bridge/`, `scripts/yt-bridge.mjs`)**:
  - Local file streaming (`BlobSource` via `mediabunny`), browser tab capture (`tabCapture.ts`), and YouTube URL ingestion via a Cloudflare Worker (`worker/index.ts`) proxying to a `yt-dlp`/Cobalt bridge (`vercel-bridge/server.mjs` or `scripts/yt-bridge.mjs`).
- **ASR (`src/transcribe/`, `src/workers/whisper.worker.ts`)**:
  - `@huggingface/transformers` running Whisper in WebGPU/WASM with IndexedDB caching.
- **Scoring & Re-ranking (`src/scoring/`, `config/scoring.json`, `prompts/rerank_v1.md`, `src/workers/llmRerank.worker.ts`)**:
  - 9-feature heuristic scorer + penalty/overlap deduplication + local `Qwen2.5-0.5B` WebGPU re-ranker (1 candidate per call).
- **Reframing (`src/reframe/cropSmoothing.ts`, `src/workers/faceTrack.worker.ts`)**:
  - MediaPipe BlazeFace (~4 fps) + 3-tap median + dead-zone + velocity-clamped EMA smoothing, falling back to center/blurred-background.
- **Captions & Export (`src/captions/`, `src/render/`, `src/workers/videoExport.worker.ts`)**:
  - 6 caption presets (`bold-amber`, `neon-pill`, `kinetic-pop`, `studio-box`, `clean-minimal`, `editorial-mono`), word-by-word highlight rendering on `OffscreenCanvas`, Mediabunny WebCodecs H.264/AAC export with `@ffmpeg/ffmpeg` (`ffmpeg.wasm`) fallback.
- **UI (`src/App.tsx`, `src/components/`, `src/pipeline/useHookcutPipeline.ts`)**:
  - Compatibility check, DropZone (file / URL / tab record), PipelineStatusBar, ClipGallery, PreviewPlayer, TrimHandles, CaptionStylePicker, ExportPanel.

## 2. What Is Broken / Limitations

1. **YouTube downloading from browser**: CORS blocks direct downloads; requires deploying and maintaining a separate `yt-bridge` / Cobalt server or running `npm run yt-bridge` locally.
2. **Weak ASR (`whisper-tiny.en`)**: English-only on constrained devices, struggles with Hindi and Hinglish, and slow in WASM.
3. **Weak local LLM (`Qwen2.5-0.5B`)**: Too small for reliable viral hook detection, only evaluates 1 short candidate at a time, and is skipped entirely on devices without WebGPU / >= 6 GB RAM.
4. **Heavy browser export & debugging**: WebCodecs + `ffmpeg.wasm` + COOP/COEP headers + 5 Web Workers are fragile across browsers and hard to debug.

## 3. What Is Reusable (Ported to Python, No TS Worker Dependency)

- **`src/captions/presets.ts`**: Caption style presets (`bold-amber`, `clean-minimal`, etc.), safe margin ratios (`bottomMarginPct` ~ 0.19–0.21), and word-per-line limits (`maxWordsPerLine`: 2–4) → port into `backend/captions.py` for ASS subtitle generation.
- **`src/scoring/boundarySnap.ts`**: Word-boundary snapping (`snapRangeToWordBoundaries` midpoint logic + `0.08s` lead / `0.12s` tail padding clamped to adjacent words) → port into `backend/find_clips.py` post-checks.
- **`src/reframe/cropSmoothing.ts`**: 3-tap median outlier rejection, dead-zone (`0.03`), velocity-clamped EMA (`emaAlpha ~ 0.28`, `maxPanSpeedPerSec ~ 0.45`), and upper-third vertical bias → port into `backend/reframe.py`.
- **`config/scoring.json` & `prompts/rerank_v1.md`**: Scoring criteria (Hook, Payoff, Self-contained, Emotion/Curiosity, Ending, strict 1–100 rubric) and overlap threshold → inform the `gemini-2.5-flash` system prompt and post-check rules.
- **Frontend UI Shell (`src/App.tsx`, `ClipGallery`, `PipelineStatusBar`, `Footer`, `LegalModal`)**: Keep the dark zinc/amber UI aesthetic and clip gallery/preview/download UX, wired to the new FastAPI backend in Step 3.

## 4. Ambiguities & Simplest Choices

1. **Python version & MediaPipe**: System has Python 3.13 & 3.14; `mediapipe` wheels may require Python <= 3.12 or `mediapipe` Tasks API / OpenCV fallback. We will check wheel availability during Step 1 setup and use a clean venv with the compatible Python/MediaPipe version (or OpenCV Haar/DNN face detection fallback if MediaPipe has no wheel for installed Python).
2. **`ffmpeg` availability**: `ffmpeg` is not currently on `PATH`; we will install it via `winget` (`Gyan.FFmpeg`) during Step 1.
3. **Gemini model**: Use `gemini-2.5-flash` via the `google-genai` SDK (`from google import genai`) with `response_mime_type="application/json"` and `response_schema` (Pydantic model), `temperature=0.4`.
4. **Devanagari font**: Bundle `NotoSansDevanagari-Bold.ttf` (or `NotoSansDevanagari-Regular.ttf`) in `backend/fonts/` and pass `fontsdir` to ffmpeg's `ass` filter so Hindi/Devanagari renders without boxes.
5. **Frontend scope in Step 3**: Replace the browser-only pipeline with a clean YouTube URL input, step-by-step progress bar, and MP4 preview/download from `/api/jobs` and `/api/clips`. Remove `worker/`, `vercel-bridge/`, `scripts/yt-bridge.mjs`, `src/workers/`, `src/media/`, `src/transcribe/`, `src/scoring/`, `src/reframe/`, `src/render/`, `src/capabilities/`, and unused npm packages (`@ffmpeg/*`, `@huggingface/transformers`, `@mediapipe/tasks-vision`, `mediabunny`).
