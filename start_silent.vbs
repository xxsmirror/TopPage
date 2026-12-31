Option Explicit
Dim shell, fso, scriptDir, pythonw, runner
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = "E:\PythonEnvironment\conda\envs\TopPage\pythonw.exe"
runner = scriptDir & "\run_toppage.py"
shell.CurrentDirectory = scriptDir
shell.Run """" & pythonw & """ """ & runner & """ --minimized", 0, False
