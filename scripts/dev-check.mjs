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
  return /^GEMINI_API_KEY=\S+/m.test(raw);
}

let failed = false;
if (!hasFfmpeg()) {
  console.error('[Hookcut] ERROR: ffmpeg not found on PATH. Install with `winget install Gyan.FFmpeg` and restart your terminal.');
  failed = true;
}
if (!hasGeminiKey()) {
  console.error('[Hookcut] ERROR: GEMINI_API_KEY is missing. Copy .env.example to .env and add your Gemini API key.');
  failed = true;
}
if (!existsSync(join('venv', 'Scripts', 'python.exe')) && !existsSync(join('venv', 'bin', 'python'))) {
  console.error('[Hookcut] ERROR: Python venv not found at ./venv. Create it with `py -3.12 -m venv venv` and `pip install -r requirements.txt`.');
  failed = true;
}
if (failed) {
  process.exit(1);
}
