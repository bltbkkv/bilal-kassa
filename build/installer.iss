; ==========================================================================
;  Установщик BilalPOS (Inno Setup).
;  Перед компиляцией выполните build\build.bat — он готовит папку build\dist.
;  Откройте этот файл в Inno Setup и нажмите Compile — получится
;  build\Output\BilalPOSSetup.exe.
; ==========================================================================

#define AppName "BilalPOS"
#define AppVersion "1.0.0"
#define AppPublisher "Болотбеков Медиар Анарбекович"

[Setup]
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
; Ставим на системный диск (C:\BilalPOS), а не в Program Files — туда касса
; пишет базу и фото (папка data), и права на запись не упираются в Program Files.
DefaultDirName={sd}\BilalPOS
DisableProgramGroupPage=yes
OutputBaseFilename=BilalPOSSetup
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
; Права админа нужны, чтобы создать папку на C:\ и (опц.) автозапуск.
PrivilegesRequired=admin

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Ярлык на рабочем столе"; GroupDescription: "Ярлыки:"
Name: "autostart"; Description: "Запускать кассу при входе в Windows"; GroupDescription: "Автозапуск:"; Flags: unchecked

[Files]
; Вся подготовленная сборка (runtime + app) из build\dist.
Source: "dist\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs

[Icons]
; Ярлыки запускают киоск без видимого окна консоли (через start_hidden.vbs).
Name: "{commonprograms}\BilalPOS"; Filename: "wscript.exe"; Parameters: """{app}\app\start_hidden.vbs"""; WorkingDir: "{app}\app"
Name: "{commondesktop}\BilalPOS"; Filename: "wscript.exe"; Parameters: """{app}\app\start_hidden.vbs"""; WorkingDir: "{app}\app"; Tasks: desktopicon
Name: "{userstartup}\BilalPOS"; Filename: "wscript.exe"; Parameters: """{app}\app\start_hidden.vbs"""; WorkingDir: "{app}\app"; Tasks: autostart

[Run]
; Предложить запустить сразу после установки.
Filename: "wscript.exe"; Parameters: """{app}\app\start_hidden.vbs"""; WorkingDir: "{app}\app"; Description: "Запустить кассу сейчас"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; При удалении чистим сгенерированные папки (база/статика остаются в data —
; её не трогаем, чтобы не потерять данные случайно).
Type: filesandordirs; Name: "{app}\app\staticfiles"
