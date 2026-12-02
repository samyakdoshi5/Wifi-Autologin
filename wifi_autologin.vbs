Set WshShell = CreateObject("WScript.Shell")
Set Fso = CreateObject("Scripting.FileSystemObject")

ScriptDir = Fso.GetParentFolderName(WScript.ScriptFullName)
PythonScript = Fso.BuildPath(ScriptDir, "wifi_autologin.py")

WshShell.Run "pythonw """ & PythonScript & """", 0, False
