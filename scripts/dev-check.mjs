import { execSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

function hasFfmpeg() {
  try {
    execSync('ffmpeg -version', { stdio: 'ignore' });
    return true;
  } catch {
    const localAppData = process.env.LOCALAPPDATA || '';
    const wingetFfmpeg = join(localAppData, 'Microsoft', 'WinGet', 'Links', 'ffmpeg.exe');
    return existsSync(wingetFfmpeg);
  }
}

function hasGeminiKey() {
  if (process.env.GEMINI_API_KEY?.trim()) return true;
  if (!existsSync('.env')) return false;
  const raw = readFileSync('.env', 'utf-8');
  const m = /^GEMINI_API_KEY=(.+)$/m.exec(raw);
  return Boolean(m && m[1].trim() && m[1].trim() !== 'your_gemini_api_key_here');
}

const isWin = process.platform === 'win32';
const venvPython = isWin ? join('venv', 'Scripts', 'python.exe') : join('venv', 'bin', 'python');

let failed = false;
if (!hasFfmpeg()) {
  console.error('[Hookcut] ERROR: ffmpeg not found on PATH. Install with `winget install Gyan.FFmpeg` and restart your terminal.');
  failed = true;
}
if (!existsSync(venvPython)) {
  console.error('[Hookcut] ERROR: Python venv not found at ./venv. Run setup_and_run.bat (Windows) or ./setup_and_run.sh (macOS/Linux).');
  failed = true;
}
if (!hasGeminiKey()) {
  console.warn('[Hookcut] NOTE: GEMINI_API_KEY is not set in .env yet — you can paste it in the web UI once it opens.');
}
if (failed) {
  process.exit(1);
}
