@echo off
setlocal EnableExtensions EnableDelayedExpansion

cd /d "%~dp0"
echo ============================================
echo   Hookcut - One-Click Setup ^& Launcher
echo ============================================

set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"

:: 1. Check FFmpeg
where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo [1/5] FFmpeg not found. Installing via winget...
    winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
    set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
    where ffmpeg >nul 2>nul
    if errorlevel 1 (
        echo ERROR: FFmpeg installation failed. Install FFmpeg manually and re-run.
        pause
        exit /b 1
    )
) else (
    echo [1/5] FFmpeg OK.
)

:: 2. Check Node.js
where node >nul 2>nul
if errorlevel 1 (
    echo [2/5] Node.js not found. Installing Node.js LTS via winget...
    winget install -e --id OpenJS.NodeJS.LTS --accept-source-agreements --accept-package-agreements
    set "PATH=%ProgramFiles%\nodejs;%PATH%"
    where node >nul 2>nul
    if errorlevel 1 (
        echo ERROR: Node.js installation failed. Install Node.js 20+ and re-run.
        pause
        exit /b 1
    )
) else (
    echo [2/5] Node.js OK.
)

:: 3. Setup Python 3.12 venv on first run
if not exist "venv\Scripts\python.exe" (
    echo [3/5] Creating Python virtual environment...
    set "PY_CMD="
    py -3.12 --version >nul 2>nul && set "PY_CMD=py -3.12"
    if not defined PY_CMD (
        py -3.11 --version >nul 2>nul && set "PY_CMD=py -3.11"
    )
    if not defined PY_CMD (
        py -3.10 --version >nul 2>nul && set "PY_CMD=py -3.10"
    )
    if not defined PY_CMD (
        echo Python 3.10-3.12 not found. Installing Python 3.12 via winget...
        winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
        set "PY_CMD=py -3.12"
    )
    !PY_CMD! -m venv venv
    if errorlevel 1 (
        echo ERROR: Failed to create Python venv.
        pause
        exit /b 1
    )
    echo Installing Python dependencies (first run takes a few minutes)...
    venv\Scripts\python.exe -m pip install --upgrade pip
    venv\Scripts\pip.exe install -r requirements.txt
    if errorlevel 1 (
        echo ERROR: pip install failed.
        pause
        exit /b 1
    )
    nvidia-smi >nul 2>nul
    if not errorlevel 1 (
        echo NVIDIA GPU detected! Installing CUDA runtime libraries for fast transcription...
        venv\Scripts\pip.exe install nvidia-cublas-cu12 nvidia-cudnn-cu12
    )
) else (
    echo [3/5] Python venv OK.
)

:: 4. Install Node dependencies on first run
if not exist "node_modules" (
    echo [4/5] Installing frontend packages...
    call npm install
    if errorlevel 1 (
        echo ERROR: npm install failed.
        pause
        exit /b 1
    )
) else (
    echo [4/5] Frontend packages OK.
)

:: 5. Ensure .env exists
if not exist ".env" (
    if exist ".env.example" copy /Y ".env.example" ".env" >nul
)

echo [5/5] Starting Hookcut at http://localhost:5173 ...
start "" cmd /c "timeout /t 4 >nul & start http://localhost:5173"
call npm run dev
pause
