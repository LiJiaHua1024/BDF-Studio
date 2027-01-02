# Checks or removes BDF Studio persistent AI engine subdirectories (envs, external, cache)
# during uninstall without touching user projects, rendered audio, or DiffSinger voicebanks.
# Keep this file ASCII: Windows PowerShell 5.1 reads BOM-less scripts with the ANSI code page.

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('check', 'clean')]
    [string]$Action
)

function Test-UnsafeRootPath([string]$candidate) {
    if (-not $candidate) { return $true }
    try {
        $full = [System.IO.Path]::GetFullPath($candidate).TrimEnd([char]92)
        $rootDir = [System.IO.Path]::GetPathRoot($full)
        if (-not $rootDir -or $full.Equals($rootDir.TrimEnd([char]92), [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
        foreach ($envName in @('SystemRoot', 'ProgramFiles', 'ProgramFiles(x86)')) {
            $sysDir = [Environment]::GetEnvironmentVariable($envName)
            if (-not $sysDir) { continue }
            $sysNorm = [System.IO.Path]::GetFullPath($sysDir).TrimEnd([char]92)
            if ($full.Equals($sysNorm, [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
            if ($envName -eq 'SystemRoot' -and $full.StartsWith($sysNorm + [char]92, [System.StringComparison]::OrdinalIgnoreCase)) {
                return $true
            }
        }
        return $false
    } catch {
        return $true
    }
}

$dataDir = $env:BDF_STUDIO_DATA_DIR
if (-not $dataDir -and $env:LOCALAPPDATA) {
    $dataDir = Join-Path $env:LOCALAPPDATA 'studio.bdf.workstation\BDFStudioData'
}
if (-not $dataDir) { exit 0 }

$defaultAiRoot = [System.IO.Path]::GetFullPath((Join-Path $dataDir 'ai')).TrimEnd([char]92)
$aiRoot = $defaultAiRoot
$settingsFile = Join-Path $dataDir 'engine_settings.json'
if (Test-Path -LiteralPath $settingsFile) {
    try {
        $settings = Get-Content -LiteralPath $settingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($settings.ai_root) {
            $candidate = [string]$settings.ai_root
            if ([System.IO.Path]::IsPathRooted($candidate)) {
                $aiRoot = [System.IO.Path]::GetFullPath($candidate).TrimEnd([char]92)
            }
        }
    } catch { }
}
if ($env:BDF_STUDIO_AI_ROOT -and [System.IO.Path]::IsPathRooted($env:BDF_STUDIO_AI_ROOT)) {
    $aiRoot = [System.IO.Path]::GetFullPath($env:BDF_STUDIO_AI_ROOT).TrimEnd([char]92)
}

if (Test-UnsafeRootPath $aiRoot) { exit 0 }

$isDefaultRoot = $aiRoot.Equals($defaultAiRoot, [System.StringComparison]::OrdinalIgnoreCase)
$found = $false

function Remove-IfEmptyDir([string]$dirPath) {
    try {
        if ((Test-Path -LiteralPath $dirPath) -and -not (Get-ChildItem -LiteralPath $dirPath -Force -ErrorAction SilentlyContinue)) {
            Remove-Item -LiteralPath $dirPath -Force -ErrorAction SilentlyContinue
        }
    } catch { }
}

if ($isDefaultRoot) {
    foreach ($sub in @('envs', 'external', 'cache')) {
        $target = Join-Path $aiRoot $sub
        if (Test-Path -LiteralPath $target) {
            $found = $true
            if ($Action -eq 'clean') {
                Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
} else {
    # Custom ai_root may be a shared user directory; remove only BDF Studio owned children.
    $envsDir = Join-Path $aiRoot 'envs'
    if (Test-Path -LiteralPath $envsDir) {
        $envChildren = @(Get-ChildItem -LiteralPath $envsDir -Directory -Force -ErrorAction SilentlyContinue | Where-Object {
            $_.Name -match '^(\.)?py3\d+($|\.)'
        })
        foreach ($child in $envChildren) {
            $found = $true
            if ($Action -eq 'clean') {
                Remove-Item -LiteralPath $child.FullName -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
        if ($Action -eq 'clean') { Remove-IfEmptyDir $envsDir }
    }

    $extDir = Join-Path $aiRoot 'external'
    if (Test-Path -LiteralPath $extDir) {
        foreach ($repoName in @('SoulX-Singer', 'ACE-Step-1.5')) {
            $repoPath = Join-Path $extDir $repoName
            if (Test-Path -LiteralPath $repoPath) {
                $found = $true
                if ($Action -eq 'clean') {
                    Remove-Item -LiteralPath $repoPath -Recurse -Force -ErrorAction SilentlyContinue
                }
            }
        }
        if ($Action -eq 'clean') { Remove-IfEmptyDir $extDir }
    }

    $cacheDir = Join-Path $aiRoot 'cache'
    if (Test-Path -LiteralPath $cacheDir) {
        foreach ($cacheSub in @('pip', 'hf', 'torch')) {
            $subPath = Join-Path $cacheDir $cacheSub
            if (Test-Path -LiteralPath $subPath) {
                $found = $true
                if ($Action -eq 'clean') {
                    Remove-Item -LiteralPath $subPath -Recurse -Force -ErrorAction SilentlyContinue
                }
            }
        }
        if ($Action -eq 'clean') { Remove-IfEmptyDir $cacheDir }
    }
}

if ($Action -eq 'check') {
    if ($found) { exit 10 } else { exit 0 }
}

if ($Action -eq 'clean') {
    if ($isDefaultRoot) {
        Remove-IfEmptyDir $aiRoot
    }
    exit 0
}
