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

; Tauri's APP_UNASSOCIATE restores ${FILECLASS}_backup into (default) and deletes the ProgID,
; leaving Software\Classes\.${EXT} behind (often empty or pointing at the deleted ProgID when
; reinstalling over an older copy). Remove our backup value and delete the key if empty or still
; pointing at our own ProgID while preserving third-party associations.
!macro _BDF_CLEAN_FILE_ASSOC EXT FILECLASS
  DeleteRegValue SHCTX "Software\Classes\.${EXT}" "${FILECLASS}_backup"
  ReadRegStr $R0 SHCTX "Software\Classes\.${EXT}" ""
  ${If} $R0 == ""
  ${OrIf} $R0 == "${FILECLASS}"
    DeleteRegValue SHCTX "Software\Classes\.${EXT}" ""
    DeleteRegKey /ifempty SHCTX "Software\Classes\.${EXT}"
  ${EndIf}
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

!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $UpdateMode <> 1
    Push $R0
    !insertmacro _BDF_CLEAN_FILE_ASSOC "bdfproj" "BDF Studio Project"
    !insertmacro _BDF_CLEAN_FILE_ASSOC "ustx" "OpenUtau Project"
    !insertmacro _BDF_CLEAN_FILE_ASSOC "svp" "Synthesizer V Project"
    ; The runtime writes __pycache__/*.nbc/*.nbi bytecode after install, which defeats the
    ; template's non-recursive RMDir. Drop only the bundled runtime tree, then remove the
    ; now-empty parents without /r so files a user dropped into $INSTDIR survive.
    ${If} $INSTDIR != ""
      RMDir /r /REBOOTOK "$INSTDIR\resources\runtime"
      RMDir /REBOOTOK "$INSTDIR\resources"
      RMDir /REBOOTOK "$INSTDIR"
    ${EndIf}
    ; Tauri stores the install location in HKCU\Software\bdf\BDF Studio and only clears it
    ; when "Delete app data" is ticked; a normal uninstall must not leave it behind.
    DeleteRegKey SHCTX "${MANUPRODUCTKEY}"
    DeleteRegKey /ifempty SHCTX "${MANUKEY}"
    System::Call "shell32::SHChangeNotify(i,i,i,i) (0x08000000, 0x1000, 0, 0)"
    Pop $R0
  ${EndIf}
!macroend
