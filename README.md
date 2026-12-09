# Hookcut

**Hookcut** turns any YouTube video into **5–10 vertical 9:16 MP4 Shorts** (30–90s) with burned-in word-by-word captions, viral titles, and hashtags. Works seamlessly for **English, Hindi, and Hinglish**.

---

## Architecture

```mermaid
flowchart LR
  UI["React + Vite UI\n(src/App.tsx)"] -->|"/api/jobs & /api/clips"| API["FastAPI Server\n(backend/api.py)"]
  CLI["CLI\n(python -m backend.main)"] --> DL
  API --> DL["1. download.py\nyt-dlp + cache/"]
  DL --> TR["2. transcribe.py\nfaster-whisper (CUDA / CPU int8)"]
  TR --> LLM["3. find_clips.py\nGemini Flash + Word Snap + Post-checks"]
  LLM --> CUT["4. cut.py\nffmpeg accurate re-encode"]
  CUT --> REF["5. reframe.py\nMediaPipe BlazeFace 9:16 + EMA"]
  REF --> CAP["6. captions.py\nASS Word Highlight + Roman/Devanagari"]
  CAP --> EXP["7. export.py\noutput/<video_title>/clip_01.mp4 + metadata.json"]
```

---

## 1-Click Quick Start (Recommended for All Users)

1. Download or clone this repository (`git clone https://github.com/jayantshringi/Hookcut.git`).
2. Get a free Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).
3. Launch Hookcut:
   - **Windows**: Double-click `setup_and_run.bat` (automatically checks/installs FFmpeg, Python 3.12, Node.js, creates `venv`, installs dependencies + CUDA libs if an NVIDIA GPU is present, and opens `http://localhost:5173`).
   - **macOS / Linux**: Run `chmod +x setup_and_run.sh && ./setup_and_run.sh`.
4. Paste your Gemini API key right into the banner in the web UI (saved locally to `.env`), paste any YouTube link, and click **Generate Shorts**.

---

## Manual Setup (Windows)

### Prerequisites
- **Python 3.10–3.12** (Python 3.12 recommended for prebuilt `mediapipe` and `ctranslate2` wheels: `winget install Python.Python.3.12`)
- **FFmpeg** (`winget install Gyan.FFmpeg`, then open a new terminal and verify `ffmpeg -version`)
- **Node.js 20+** (for the React web UI)
- **Gemini API Key** from [Google AI Studio](https://aistudio.google.com/)

### Installation

```powershell
# 1. Create and activate Python 3.12 virtual environment
py -3.12 -m venv venv
.\venv\Scripts\Activate.ps1

# 2. Install Python dependencies
pip install -r requirements.txt

# (Optional, for NVIDIA CUDA GPU transcription)
pip install nvidia-cublas-cu12 nvidia-cudnn-cu12

# 3. Install frontend dependencies
npm install

# 4. Configure your API key (.env is gitignored — never commit it)
Copy-Item .env.example .env
# Edit .env and set GEMINI_API_KEY=your_key_here
```

---

## Running the CLI

```powershell
.\venv\Scripts\python.exe -m backend.main "https://www.youtube.com/watch?v=VIDEO_ID"
```

### Common CLI Options

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--clips` | `8` | Target number of clips (`5–10`) |
| `--model` | `small` | `faster-whisper` model (`tiny`, `base`, `small`, `medium`, `large-v3`) |
| `--language` | `auto` | Force Whisper language (`en`, `hi`, etc.) or auto-detect |
| `--caption-script` | `auto` | `roman` (Hinglish, default for Hindi), `native` (Devanagari/original), or `auto` |
| `--style` | `clean-minimal` | Caption preset (`clean-minimal`, `bold-amber`, `neon-pill`, `kinetic-pop`, `studio-box`, `editorial-mono`) |
| `--dry-run` | `false` | Stop after Gemini clip selection and print the summary table without rendering |
| `--cookies-from-browser` | `None` | Pass browser cookies to `yt-dlp` (`chrome`, `edge`, `firefox`) |
| `--insecure` | `false` | Disable SSL certificate verification in `yt-dlp` (only for SSL-inspecting proxies) |

Outputs are saved to `output/<video_title>/clip_01.mp4 ...` alongside `metadata.json`.

---

## Running the Web UI

Start both the FastAPI backend (`127.0.0.1:8000`) and the Vite frontend (`localhost:5173`) with one command:

```powershell
npm run dev
```

`npm run dev` runs a preflight check (`scripts/dev-check.mjs`) verifying `ffmpeg`, `GEMINI_API_KEY` in `.env`, and `./venv` before launching `uvicorn` and `vite`.

---

## Testing

```powershell
.\venv\Scripts\python.exe -m pytest tests/python -v
npm run typecheck
npm run build
```

---

## Troubleshooting

- **`ffmpeg not found`**: Run `winget install Gyan.FFmpeg` and restart your terminal so `PATH` refreshes.
- **SSL `CERTIFICATE_VERIFY_FAILED` in `yt-dlp`**: Hookcut injects `truststore` so Python uses the Windows certificate store. If you are behind a corporate/TLS proxy whose root CA is not installed, pass `--insecure` to the CLI.
- **CUDA `cublas64_12.dll` missing**: Install `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` inside `venv`. Hookcut automatically registers `nvidia/*/bin` DLL directories at runtime and falls back to CPU `int8` with a warning if CUDA is unavailable.
- **Gemini model `404` / `503`**: Hookcut defaults to `gemini-3.5-flash-lite` with automatic fallback to `gemini-3.5-flash` / `gemini-3.8-flash` / `gemini-3.1-flash-lite`. Override via `GEMINI_MODEL=...` in `.env`.
- **YouTube bot check / age-restricted video**: Pass `--cookies-from-browser chrome` (or `edge`) while signed into YouTube, and keep `yt-dlp` updated (`pip install -U yt-dlp`).
- **Devanagari vs Roman Hinglish captions**: For Hindi videos (`hi`), `--caption-script` defaults to `roman` (transliterated Hinglish). Pass `--caption-script native` to burn Devanagari captions using the bundled `NotoSansDevanagari-Bold.ttf`.

---

## License

[MIT](./LICENSE)
