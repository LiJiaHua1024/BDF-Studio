; Captured here because inside a macro __FILEDIR__ would point at the generated installer script.
!define BDF_HOOKS_DIR "${__FILEDIR__}"

; NSIS truncates strings at 1024 characters, so the PowerShell logic lives in its own file.
; An inline -Command longer than that reaches PowerShell cut off and stops nothing.
!macro _BDF_STOP_INSTALL_DIR_PROCESSES
  DetailPrint "Stopping running BDF Studio processes in $INSTDIR..."
  InitPluginsDir
  File "/oname=$PLUGINSDIR\bdf-stop-processes.ps1" "${BDF_HOOKS_DIR}\stop-processes.ps1"
  System::Call 'Kernel32::SetEnvironmentVariable(t "BDF_NSIS_INSTDIR", t "$INSTDIR")'
  nsExec::ExecToLog 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\bdf-stop-processes.ps1"'
  Pop $0
  DetailPrint "Process cleanup exit code: $0"
!macroend

!macro NSIS_HOOK_PREINSTALL
  Push $0
  !insertmacro _BDF_STOP_INSTALL_DIR_PROCESSES
  Pop $0
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  Push $0
  !insertmacro _BDF_STOP_INSTALL_DIR_PROCESSES
  Pop $0
!macroend
