Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = base
venvPython = base & "\.venv\Scripts\python.exe"
If fso.FileExists(venvPython) Then
  shell.Run """" & venvPython & """ -m daily_reporter.cli daemon -c config.yaml -p profile.yaml", 0, False
Else
  shell.Run "py -m daily_reporter.cli daemon -c config.yaml -p profile.yaml", 0, False
End If
