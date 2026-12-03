@echo off
rem ==========================================================================
rem  Запуск кассы Bilal Kassa: поднимает сервер (waitress) и открывает Chrome
rem  в режиме киоска. Кладётся в папку app установленной кассы. Данные (база,
rem  фото, ключ) пишутся в соседнюю папку ..\data — она доступна на запись.
rem ==========================================================================
chcp 65001 >nul
set "APPDIR=%~dp0"
set "RT=%APPDIR%..\runtime"
set "DATA=%APPDIR%..\data"
if not exist "%DATA%" mkdir "%DATA%"
set "BILAL_DATA_DIR=%DATA%"

rem --- секретный ключ Django: генерируем один раз, храним в data\secret.key ---
if not exist "%DATA%\secret.key" (
    "%RT%\python.exe" -c "import secrets;open(r'%DATA%\secret.key','w').write(secrets.token_urlsafe(50))"
)
set /p BILAL_SECRET_KEY=<"%DATA%\secret.key"

cd /d "%APPDIR%"

rem --- запускаем сервер, если порт 8000 ещё не слушается ---
powershell -NoProfile -Command "try{(New-Object Net.Sockets.TcpClient).Connect('127.0.0.1',8000);exit 0}catch{exit 1}" >nul 2>&1
if errorlevel 1 (
    echo Запускаю сервер кассы...
    start "Bilal Kassa server" /min "%RT%\python.exe" "%APPDIR%server.py"
) else (
    echo Сервер уже работает.
)

rem --- ждём, пока сервер поднимется (до 60 секунд) ---
set /a TRIES=0
:waitloop
powershell -NoProfile -Command "try{(New-Object Net.Sockets.TcpClient).Connect('127.0.0.1',8000);exit 0}catch{exit 1}" >nul 2>&1
if not errorlevel 1 goto ready
set /a TRIES+=1
if %TRIES% geq 60 (
    echo Сервер не запустился за 60 секунд.
    pause
    exit /b 1
)
timeout /t 1 /nobreak >nul
goto waitloop

:ready
set "CHROME=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
start "" "%CHROME%" --kiosk "http://127.0.0.1:8000/menu/" ^
 --autoplay-policy=no-user-gesture-required ^
 --no-first-run ^
 --disable-session-crashed-bubble ^
 --disable-infobars ^
 --disable-pinch ^
 --overscroll-history-navigation=0 ^
 --user-data-dir="%DATA%\chrome"

exit /b 0
