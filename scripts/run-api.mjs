import { spawn } from 'node:child_process';
import { join } from 'node:path';

const isWin = process.platform === 'win32';
const py = isWin ? join('venv', 'Scripts', 'python.exe') : join('venv', 'bin', 'python');

const child = spawn(py, ['-m', 'uvicorn', 'backend.api:app', '--host', '127.0.0.1', '--port', '8000'], {
  stdio: 'inherit',
});

child.on('exit', (code) => {
  process.exit(code ?? 0);
});
