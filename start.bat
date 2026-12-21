@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

cd /d "%~dp0"

set "PY_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
  set "PY_CMD=py -3"
) else (
  python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
  if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
  echo [BDF Studio] Python 3.10 or newer is required on PATH or via the py launcher.
  goto :fail
)

if not exist ".venv\Scripts\python.exe" (
  echo [BDF Studio] Creating virtual environment .venv...
  %PY_CMD% -m venv .venv
  if errorlevel 1 goto :fail
)

".venv\Scripts\python.exe" -c "import fastapi, uvicorn, bdf_studio.server.app" >nul 2>&1
if errorlevel 1 (
  if "%BDF_STUDIO_INSTALL_DEV%"=="1" (
    ".venv\Scripts\python.exe" -m pip install -e ".[dev]"
  ) else (
    ".venv\Scripts\python.exe" -m pip install -e .
  )
  if errorlevel 1 goto :fail
)

if not exist "frontend\dist\index.html" (
  where npm >nul 2>&1
  if errorlevel 1 (
    echo [BDF Studio] Node.js 18+ and npm are required to build frontend\dist.
    goto :fail
  )
  if not exist "frontend\node_modules" (
    pushd frontend
    call npm install
    if errorlevel 1 (
      popd
      goto :fail
    )
    popd
  )
  pushd frontend
  call npm run build
  if errorlevel 1 (
    popd
    goto :fail
  )
  popd
)

where ffmpeg >nul 2>&1
if errorlevel 1 (
  echo [BDF Studio] Warning: ffmpeg was not found on PATH.
  echo [BDF Studio] Audio Warp, WAV loudness export, and karaoke MP4 export need full FFmpeg:
  echo [BDF Studio]   winget install Gyan.FFmpeg
)

".venv\Scripts\python.exe" -c "import sys, numpy, scipy.stats; sys.exit(1 if numpy.__version__.startswith('1.') else 0)" >nul 2>&1
if errorlevel 1 (
  echo [BDF Studio] Repairing NumPy 2.x / SciPy binary compatibility...
  ".venv\Scripts\python.exe" -m pip install --upgrade "numpy>=2.0,<2.6" "scipy>=1.15.3" "numba>=0.63.1"
  if errorlevel 1 goto :fail
)

set "BDF_STUDIO_WEB_FLAG=0"
set "BDF_STUDIO_OPEN_BROWSER_FLAG=0"
if "%BDF_STUDIO_WEB%"=="1" set "BDF_STUDIO_WEB_FLAG=1"
for %%A in (%*) do (
  if /I "%%~A"=="--web" set "BDF_STUDIO_WEB_FLAG=1"
  if /I "%%~A"=="--open-browser" set "BDF_STUDIO_OPEN_BROWSER_FLAG=1"
)
set "BDF_STUDIO_HEADLESS_WEB=0"
if "%BDF_STUDIO_WEB_FLAG%"=="1" (
  if "%BDF_STUDIO_OPEN_BROWSER_FLAG%"=="0" set "BDF_STUDIO_HEADLESS_WEB=1"
)

if "%BDF_STUDIO_HEADLESS_WEB%"=="1" (
  ".venv\Scripts\python.exe" -m bdf_studio.server.app %*
  if errorlevel 1 goto :fail
  exit /b 0
)

echo [BDF Studio] Starting local server in browser mode ^(for the native Tauri v2 desktop app, use BDFStudio-Setup-x64.exe^)...
if "%BDF_STUDIO_OPEN_BROWSER_FLAG%"=="1" (
  ".venv\Scripts\python.exe" -m bdf_studio.server.app %*
) else (
  ".venv\Scripts\python.exe" -m bdf_studio.server.app --open-browser %*
)
if errorlevel 1 goto :fail
exit /b 0

:fail
echo [BDF Studio] Startup failed with error code %errorlevel%.
pause
exit /b 1
