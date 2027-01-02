[CmdletBinding()]
param(
    [string]$BindHost = $(if ($env:BDF_STUDIO_HOST) { $env:BDF_STUDIO_HOST } else { "127.0.0.1" }),
    [int]$Port = $(if ($env:BDF_STUDIO_PORT) { [int]$env:BDF_STUDIO_PORT } else { 8787 }),
    [switch]$OpenBrowser,
    [switch]$Web,
    [switch]$InstallShortcut,
    [switch]$WithAudio,
    [switch]$WithGpu,
    [switch]$SkipBuild,
    [string]$HfEndpoint = $env:HF_ENDPOINT
)

$ErrorActionPreference = "Stop"

try {
    [Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch {
}

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
if (-not [string]::IsNullOrWhiteSpace($HfEndpoint)) {
    $HfEndpoint = $HfEndpoint.Trim()
    $env:HF_ENDPOINT = $HfEndpoint
} else {
    $HfEndpoint = ""
}

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Resolve-Python310 {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if (Get-Command py -ErrorAction SilentlyContinue) {
            & py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" *> $null
            if ($LASTEXITCODE -eq 0) {
                return @("py", "-3")
            }
        }
        if (Get-Command python -ErrorAction SilentlyContinue) {
            & python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" *> $null
            if ($LASTEXITCODE -eq 0) {
                return @("python")
            }
        }
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    throw "Python 3.10+ is required on PATH (or install via python.org / winget install Python.Python.3.12)."
}

function Test-PythonCommand {
    param(
        [string]$PythonExe,
        [string]$Code
    )
    # PowerShell 5.1 treats stderr emitted through *> $null as a terminating
    # NativeCommandError when $ErrorActionPreference is Stop. Dependency probes
    # are expected to fail, so temporarily relax the preference while probing.
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $PythonExe -c $Code *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

$PyLauncher = @(Resolve-Python310)
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "[BDF Studio] Creating .venv..."
    if ($PyLauncher.Length -gt 1) {
        & $PyLauncher[0] $PyLauncher[1] -m venv .venv
    } else {
        & $PyLauncher[0] -m venv .venv
    }
    if ($LASTEXITCODE -ne 0) { throw "Failed to create .venv" }
}

$HasBaseDeps = Test-PythonCommand -PythonExe $VenvPython -Code "import fastapi, huggingface_hub, bdf_studio.server.app"

if (-not $HasBaseDeps) {
    Write-Host "[BDF Studio] Installing BDF Studio base package (.)..."
    & $VenvPython -m pip install -e .
    if ($LASTEXITCODE -ne 0) { throw "pip install -e . failed" }
}

if ($WithGpu) {
    Write-Host "[BDF Studio] Bootstrapping GPU engines, CUDA PyTorch, and weights..."
    $BootstrapArgs = @("scripts/bootstrap_models.py", "--install-deps")
    if ($HfEndpoint) {
        $BootstrapArgs += @("--hf-endpoint", $HfEndpoint)
    }
    & $VenvPython @BootstrapArgs
    if ($LASTEXITCODE -ne 0) { throw "scripts/bootstrap_models.py failed" }

    if (-not (Test-PythonCommand -PythonExe $VenvPython -Code "import demucs, faster_whisper, librosa")) {
        Write-Host "[BDF Studio] Ensuring .[gpu] dependencies..."
        & $VenvPython -m pip install -e ".[gpu]"
        if ($LASTEXITCODE -ne 0) { throw "pip install -e .[gpu] failed" }
    }

    Write-Host "[BDF Studio] Verifying ONNX Runtime GPU acceleration..."
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        & $VenvPython scripts/bootstrap_models.py --ensure-ort-gpu
        if ($LASTEXITCODE -ne 0) { throw "scripts/bootstrap_models.py --ensure-ort-gpu failed" }
    } else {
        & $VenvPython scripts/bootstrap_models.py --ensure-ort-dml
        if ($LASTEXITCODE -ne 0) { throw "scripts/bootstrap_models.py --ensure-ort-dml failed" }
    }
} elseif ($WithAudio) {
    if (-not (Test-PythonCommand -PythonExe $VenvPython -Code "import librosa, faster_whisper")) {
        Write-Host "[BDF Studio] Installing BDF Studio audio extras (.[audio])..."
        & $VenvPython -m pip install -e ".[audio]"
        if ($LASTEXITCODE -ne 0) { throw "pip install -e .[audio] failed" }
    }
}

$DistIndex = Join-Path $Root "frontend\dist\index.html"
if (-not $SkipBuild -and -not (Test-Path $DistIndex)) {
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
        throw "Node.js 18+ and npm are required to build frontend\dist."
    }
    Push-Location (Join-Path $Root "frontend")
    try {
        if (-not (Test-Path "node_modules")) {
            & npm install
            if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
        }
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build failed" }
    } finally {
        Pop-Location
    }
}

$Ffmpeg = Get-Command ffmpeg -ErrorAction SilentlyContinue
if (-not $Ffmpeg) {
    Write-Warning "ffmpeg not found on PATH. Install full FFmpeg (e.g. 'winget install Gyan.FFmpeg') and restart your terminal."
} else {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $FilterOutput = (& ffmpeg -hide_banner -filters 2>&1) -join "`n"
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($FilterOutput -notmatch "\brubberband\b" -or $FilterOutput -notmatch "\bsubtitles\b") {
        Write-Warning "Installed ffmpeg appears to lack librubberband or libass ('subtitles'). Install full FFmpeg: winget install Gyan.FFmpeg"
    }
}

if (-not (Test-PythonCommand -PythonExe $VenvPython -Code "import sys, numpy, scipy.stats; sys.exit(1 if numpy.__version__.startswith('1.') else 0)")) {
    Write-Host "[BDF Studio] Repairing NumPy 2.x / SciPy binary compatibility..."
    & $VenvPython -m pip install --upgrade "numpy>=2.0,<2.6" "scipy>=1.15.3" "numba>=0.63.1"
    if ($LASTEXITCODE -ne 0) { throw "NumPy/SciPy repair failed" }
}

if ($InstallShortcut) {
    Write-Host "[BDF Studio] Installing per-user desktop and Start Menu shortcuts..."
    $ShortcutArgs = @(
        "scripts/install_desktop_shortcut.py",
        "--host", $BindHost,
        "--port", "$Port",
        "--working-directory", $Root
    )
    & $VenvPython @ShortcutArgs
    if ($LASTEXITCODE -ne 0) { throw "install_desktop_shortcut.py failed" }
}

$HeadlessWebOnly = $Web -and (-not $OpenBrowser)
$ServerArgs = @("-m", "bdf_studio.server.app", "--host", $BindHost, "--port", "$Port")
if (-not $HeadlessWebOnly) {
    $ServerArgs += "--open-browser"
}
Write-Host "[BDF Studio] Starting local server on http://${BindHost}:${Port} (use BDFStudio-Setup-x64.exe for the Tauri v2 desktop app)..."
& $VenvPython @ServerArgs
exit $LASTEXITCODE
