# Stops BDF Studio processes before the installer replaces or removes files. Run by the Windows
# installer (bdf-studio.iss), which passes the install directory in BDF_INSTALL_DIR (or legacy
# BDF_NSIS_INSTDIR) to avoid command line quoting problems.
# Only the desktop shell and the bundled runtime are matched, so installing into a shared
# directory (for example D:\Tools) never stops unrelated programs.
# Keep this file ASCII: Windows PowerShell 5.1 reads BOM-less scripts with the ANSI code page.

$raw = $env:BDF_INSTALL_DIR
if (-not $raw) { $raw = $env:BDF_NSIS_INSTDIR }
if (-not $raw) { exit 0 }
$root = [System.IO.Path]::GetFullPath($raw).TrimEnd([char]92) + [char]92
$shellExe = $root + 'bdf-studio.exe'
$runtimeRoot = $root + 'resources\runtime\'

# Never stop this script or the installer processes that started it, but stop walking the
# ancestor chain once we reach the old bdf-studio.exe or bundled runtime so an in-app update
# launcher parent process still exiting does not get skipped.
$procs = @(Get-CimInstance Win32_Process)
$byId = @{}
foreach ($item in $procs) { $byId[[int]$item.ProcessId] = $item }
$skip = New-Object System.Collections.Generic.HashSet[int]
$cur = [int]$PID
while ($cur -gt 0) {
    if ($cur -ne [int]$PID -and $byId.ContainsKey($cur)) {
        $ancExe = $byId[$cur].ExecutablePath
        if ($ancExe -and (
            $ancExe.Equals($shellExe, [System.StringComparison]::OrdinalIgnoreCase) -or
            $ancExe.StartsWith($runtimeRoot, [System.StringComparison]::OrdinalIgnoreCase))) {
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
            $exe.StartsWith($runtimeRoot, [System.StringComparison]::OrdinalIgnoreCase))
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
