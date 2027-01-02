# Stops BDF Studio processes before the installer replaces or removes files. Run by the Windows
# installer (bdf-studio.iss), which passes the install directory in BDF_INSTALL_DIR (or legacy
# BDF_NSIS_INSTDIR) to avoid command line quoting problems.
# Matches the desktop shell, the bundled runtime, and persistent engine workers launched from
# BDFStudioData\ai\envs (or a custom ai_root configured in engine_settings.json).
# Keep this file ASCII: Windows PowerShell 5.1 reads BOM-less scripts with the ANSI code page.

$raw = $env:BDF_INSTALL_DIR
if (-not $raw) { $raw = $env:BDF_NSIS_INSTDIR }
if (-not $raw) { exit 0 }
$root = [System.IO.Path]::GetFullPath($raw).TrimEnd([char]92) + [char]92
$shellExe = $root + 'bdf-studio.exe'
$runtimeRoot = $root + 'resources\runtime\'

$engineRoots = New-Object System.Collections.Generic.List[string]
function Add-EngineEnvPrefix([string]$candidate) {
    if (-not $candidate) { return }
    try {
        $full = [System.IO.Path]::GetFullPath($candidate)
        $rootDir = [System.IO.Path]::GetPathRoot($full)
        if (-not $rootDir -or $full.TrimEnd([char]92).Equals($rootDir.TrimEnd([char]92), [System.StringComparison]::OrdinalIgnoreCase)) {
            return
        }
        $norm = $full.TrimEnd([char]92) + [char]92
        if (-not $engineRoots.Contains($norm)) { $null = $engineRoots.Add($norm) }
    } catch { }
}

$dataDir = $env:BDF_STUDIO_DATA_DIR
if (-not $dataDir -and $env:LOCALAPPDATA) {
    $dataDir = Join-Path $env:LOCALAPPDATA 'studio.bdf.workstation\BDFStudioData'
}
if ($dataDir) {
    Add-EngineEnvPrefix (Join-Path $dataDir 'ai\envs')
    Add-EngineEnvPrefix (Join-Path $dataDir 'envs')
    $settingsFile = Join-Path $dataDir 'engine_settings.json'
    if (Test-Path -LiteralPath $settingsFile) {
        try {
            $settings = Get-Content -LiteralPath $settingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($settings.ai_root) { Add-EngineEnvPrefix (Join-Path ([string]$settings.ai_root) 'envs') }
            if ($settings.previous_ai_root) { Add-EngineEnvPrefix (Join-Path ([string]$settings.previous_ai_root) 'envs') }
        } catch { }
    }
}
if ($env:BDF_STUDIO_ENGINE_ENV_DIR) { Add-EngineEnvPrefix $env:BDF_STUDIO_ENGINE_ENV_DIR }
if ($env:BDF_STUDIO_AI_ROOT) { Add-EngineEnvPrefix (Join-Path $env:BDF_STUDIO_AI_ROOT 'envs') }

function Test-UnderEngineEnv($proc) {
    $exe = $proc.ExecutablePath
    if (-not $exe) { return $false }
    foreach ($prefix in $engineRoots) {
        if ($exe.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
    }
    return $false
}

# Never stop this script or the installer processes that started it, but stop walking the
# ancestor chain once we reach the old bdf-studio.exe, bundled runtime, or engine worker so an
# in-app update launcher parent process still exiting does not get skipped.
$procs = @(Get-CimInstance Win32_Process)
$byId = @{}
foreach ($item in $procs) { $byId[[int]$item.ProcessId] = $item }
$skip = New-Object System.Collections.Generic.HashSet[int]
$cur = [int]$PID
while ($cur -gt 0) {
    if ($cur -ne [int]$PID -and $byId.ContainsKey($cur)) {
        $anc = $byId[$cur]
        $ancExe = $anc.ExecutablePath
        if ($ancExe -and (
            $ancExe.Equals($shellExe, [System.StringComparison]::OrdinalIgnoreCase) -or
            $ancExe.StartsWith($runtimeRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
            (Test-UnderEngineEnv $anc))) {
            break
        }
    }
    if (-not $skip.Add($cur)) { break }
    if ($byId.ContainsKey($cur)) { $cur = [int]$byId[$cur].ParentProcessId } else { break }
}

function Get-BdfProcess {
    param($Snapshot)
    $source = if ($null -ne $Snapshot) { $Snapshot } else { @(Get-CimInstance Win32_Process) }
    $source | Where-Object {
        $exe = $_.ExecutablePath
        $exe -and -not $skip.Contains([int]$_.ProcessId) -and (
            $exe.Equals($shellExe, [System.StringComparison]::OrdinalIgnoreCase) -or
            $exe.StartsWith($runtimeRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
            (Test-UnderEngineEnv $_))
    }
}

$targets = @(Get-BdfProcess -Snapshot $procs)
foreach ($p in $targets) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
# Wait up to three seconds so file handles are released before the installer writes.
if ($targets.Count -gt 0) {
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Milliseconds 200
        if (@(Get-BdfProcess).Count -eq 0) { break }
    }
}
