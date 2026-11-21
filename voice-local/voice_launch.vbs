' Запуск службы локального голоса Кары скрытно, с задержкой после входа.
' Задержка нужна, чтобы не толкаться с системой при входе.
' Путь берётся от самого файла (WScript.ScriptFullName), поэтому компонент
' можно ставить в любую папку — жёсткого пути в файле нет.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
WScript.Sleep 30000
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -File """ & dir & "\start.ps1""", 0, False