' Start Kara without a console window.
'
' Why this file exists: powershell.exe is a console program, and starting it
' creates a console window. On Windows 11 that console is handed to Windows
' Terminal, and the "-WindowStyle Hidden" switch does NOT hide it: a
' "powershell.exe" window appeared next to Kara (owner report, 06.11.2026).
'
' WScript.Shell.Run with window style 0 starts the process with a HIDDEN window,
' so the shortcut and the autostart entry go through this file instead of calling
' powershell.exe directly.
'
' Usage: wscript.exe //B //Nologo kara_launch.vbs "<path to start_kara.ps1>"
' NOTE: this file is intentionally ASCII-only: wscript reads .vbs as ANSI.

Option Explicit

Dim args, scriptPath, shell, command
Set args = WScript.Arguments
If args.Count = 0 Then
  WScript.Quit 1
End If
scriptPath = args(0)

Set shell = CreateObject("WScript.Shell")
command = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & scriptPath & """"
' 0 - hidden window, False - do not wait for it to finish
shell.Run command, 0, False
