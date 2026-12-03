' Запускает run_kiosk.bat без видимого окна консоли (для ярлыков кассы).
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = dir
sh.Run """" & dir & "\run_kiosk.bat""", 0, False
