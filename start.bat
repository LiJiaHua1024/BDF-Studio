@echo off
setlocal enabledelayedexpansion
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
  echo [OpenACE] Python 3.10 or newer is required on PATH or via the py launcher.
  goto :fail
)

if not exist ".venv\Scripts\python.exe" (
  echo [OpenACE] Creating virtual environment .venv...
  %PY_CMD% -m venv .venv
  if errorlevel 1 goto :fail
)

".venv\Scripts\python.exe" -c "import fastapi, uvicorn, openace.server.app" >nul 2>&1
if errorlevel 1 (
  if "%OPENACE_INSTALL_DEV%"=="1" (
    ".venv\Scripts\python.exe" -m pip install -e ".[dev]"
  ) else (
    ".venv\Scripts\python.exe" -m pip install -e .
  )
  if errorlevel 1 goto :fail
)

if not exist "frontend\dist\index.html" (
  where npm >nul 2>&1
  if errorlevel 1 (
    echo [OpenACE] Node.js 18+ and npm are required to build frontend\dist.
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
  echo [OpenACE] Warning: ffmpeg was not found on PATH.
  echo [OpenACE] Audio Warp, WAV loudness export, and karaoke MP4 export need full FFmpeg:
  echo [OpenACE]   winget install Gyan.FFmpeg
)

".venv\Scripts\python.exe" -c "import sys, numpy, scipy.stats; sys.exit(1 if numpy.__version__.startswith('1.') else 0)" >nul 2>&1
if errorlevel 1 (
  echo [OpenACE] Repairing NumPy 2.x / SciPy binary compatibility...
  ".venv\Scripts\python.exe" -m pip install --upgrade "numpy>=2.0,<2.6" "scipy>=1.15.3" "numba>=0.63.1"
  if errorlevel 1 goto :fail
)

set "OPENACE_WEB_MODE=0"
set "OPENACE_CONSOLE_MODE=0"
if "%OPENACE_WEB%"=="1" set "OPENACE_WEB_MODE=1"
for %%A in (%*) do (
  if /I "%%~A"=="--web" set "OPENACE_WEB_MODE=1"
  if /I "%%~A"=="--open-browser" set "OPENACE_WEB_MODE=1"
  if /I "%%~A"=="--console" set "OPENACE_CONSOLE_MODE=1"
  if /I "%%~A"=="/console" set "OPENACE_CONSOLE_MODE=1"
)

if "%OPENACE_WEB_MODE%"=="1" (
  ".venv\Scripts\python.exe" -m openace.server.app %*
  if errorlevel 1 goto :fail
  exit /b 0
)

".venv\Scripts\python.exe" -c "import webview" >nul 2>&1
if errorlevel 1 (
  echo [OpenACE] Installing desktop WebView shell ^(pywebview^)...
  ".venv\Scripts\python.exe" -m pip install -e ".[desktop]" >nul 2>&1
)

if "%OPENACE_CONSOLE_MODE%"=="1" (
  ".venv\Scripts\python.exe" -m openace.desktop --console %*
  if errorlevel 1 goto :fail
  exit /b 0
)

if exist ".venv\Scripts\pythonw.exe" (
  echo [OpenACE] Starting desktop silently with pythonw.exe...
  if defined OPENACE_DATA_DIR (
    echo [OpenACE] Runtime log: %OPENACE_DATA_DIR%\logs\openace.log
  ) else (
    echo [OpenACE] Runtime log: %CD%\data\logs\openace.log
  )
  start "OpenACE Studio" /D "%CD%" ".venv\Scripts\pythonw.exe" -m openace.desktop %*
  exit /b 0
)

echo [OpenACE] Warning: pythonw.exe was not found in .venv; using the console Python launcher.
".venv\Scripts\python.exe" -m openace.desktop --console %*
if errorlevel 1 goto :fail
exit /b 0

:fail
echo [OpenACE] Startup failed with error code %errorlevel%.
pause
exit /b 1
