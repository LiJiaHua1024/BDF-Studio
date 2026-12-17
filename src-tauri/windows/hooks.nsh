!macro _BDF_STOP_INSTALL_DIR_PROCESSES
  DetailPrint "Stopping running BDF Studio processes in $INSTDIR..."
  System::Call 'Kernel32::SetEnvironmentVariable(t "BDF_NSIS_INSTDIR", t "$INSTDIR")'
  nsExec::ExecToLog 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$$raw = $$env:BDF_NSIS_INSTDIR; if ($$raw) { $$root = [System.IO.Path]::GetFullPath($$raw).TrimEnd([char]92) + [char]92; $$procs = @(Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and $$_.ExecutablePath.StartsWith($$root, [System.StringComparison]::OrdinalIgnoreCase) }); foreach ($$p in $$procs) { try { Stop-Process -Id $$p.ProcessId -Force -ErrorAction SilentlyContinue } catch {} }; for ($$i = 0; $$i -lt 15; $$i++) { $$alive = @(Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and $$_.ExecutablePath.StartsWith($$root, [System.StringComparison]::OrdinalIgnoreCase) }); if ($$alive.Count -eq 0) { break }; Start-Sleep -Milliseconds 200 } }"'
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro _BDF_STOP_INSTALL_DIR_PROCESSES
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro _BDF_STOP_INSTALL_DIR_PROCESSES
!macroend
