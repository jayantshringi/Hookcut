# Contributing to Hookcut

Thank you for helping make **Hookcut** better! Hookcut turns YouTube videos into 9:16 vertical Shorts with word-by-word burned-in captions using a local Python + FFmpeg + Gemini backend and a React + Vite frontend.

## Code Layout

```text
backend/
  api.py          # FastAPI server (/api/health, /api/config, /api/jobs, /api/clips)
  main.py         # CLI entry point (python -m backend.main)
  download.py     # yt-dlp downloader + cache + SSL/cookie handling
  transcribe.py   # faster-whisper BatchedInferencePipeline + word timestamps
  find_clips.py   # Gemini Flash structured selection + word snap & post-checks
  cut.py          # FFmpeg discovery & frame-accurate clip cutting
  reframe.py      # MediaPipe BlazeFace 9:16 reframing + single-pass ASS/loudnorm render
  captions.py     # ASS subtitle generator + Roman Hinglish transliteration
  export.py       # Output folder + metadata.json writer
  models.py       # Shared Pydantic models
src/
  App.tsx         # React UI (URL form, advanced options, progress, clip preview)
  api.ts          # Typed FastAPI client
tests/python/     # pytest unit tests
scripts/          # Dev preflight check & cross-platform uvicorn launcher
```

## Development Setup

1. **Prerequisites**: Python 3.10–3.12 (3.12 recommended), FFmpeg on `PATH`, Node.js 20+, and a `GEMINI_API_KEY` in `.env` (copy `.env.example` to `.env`).
2. **Create virtual environment & install dependencies**:
   ```powershell
   py -3.12 -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   npm install
   ```
   *(On macOS/Linux, use `python3.12 -m venv venv && source venv/bin/activate`.)*
3. **Run the full dev stack** (FastAPI + Vite):
   ```powershell
   npm run dev
   ```

## Verification Before Opening a PR

Run all checks locally:

```powershell
python -m pytest -v
npm run typecheck
npm run build
```

## Security & Privacy Rules

- Never commit `.env`, API keys, `cache/`, or `output/`.
- Never log `GEMINI_API_KEY` or send it anywhere other than Google's Gemini API.

## Commit & Branch Conventions

- Branch from `main` using descriptive names (`feat/...`, `fix/...`, `docs/...`, `chore/...`).
- Follow [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `test:`, `docs:`, `chore:`, `ci:`, `refactor:`, `perf:`.
- Update `CHANGELOG.md` for user-facing changes.
