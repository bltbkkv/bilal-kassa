@echo off
rem ==========================================================================
rem  Сборка автономной кассы Bilal Kassa (встраиваемый Python, без установки
rem  Python на кассу). Запускать на Windows с интернетом. Результат: папка
rem  build\dist (runtime + app) — её упаковывает установщик (installer.iss).
rem
rem  Перед сборкой один раз сгенерируйте озвучку:  python tools\build_voice.py
rem ==========================================================================
setlocal enabledelayedexpansion
chcp 65001 >nul

set "PYVER=3.11.9"
set "BUILD=%~dp0"
set "ROOT=%BUILD%.."
set "DIST=%BUILD%dist"
set "RT=%DIST%\runtime"
set "APP=%DIST%\app"
set "PYEMBED=python-%PYVER%-embed-amd64.zip"
set "PYURL=https://www.python.org/ftp/python/%PYVER%/%PYEMBED%"
set "GETPIP=https://bootstrap.pypa.io/get-pip.py"

echo [1/7] Чистим прошлую сборку...
if exist "%DIST%" rmdir /s /q "%DIST%"
mkdir "%RT%" & mkdir "%APP%"

echo [2/7] Качаем встраиваемый Python %PYVER%...
powershell -NoProfile -Command "Invoke-WebRequest '%PYURL%' -OutFile '%BUILD%%PYEMBED%'" || goto :err
powershell -NoProfile -Command "Expand-Archive -Force '%BUILD%%PYEMBED%' '%RT%'" || goto :err
del "%BUILD%%PYEMBED%"

echo [3/7] Включаем site-packages в встраиваемом Python...
rem ._pth: раскомментировать import site и добавить Lib\site-packages
> "%RT%\python311._pth" echo python311.zip
>> "%RT%\python311._pth" echo .
>> "%RT%\python311._pth" echo Lib\site-packages
>> "%RT%\python311._pth" echo import site

echo [4/7] Ставим pip и зависимости...
powershell -NoProfile -Command "Invoke-WebRequest '%GETPIP%' -OutFile '%RT%\get-pip.py'" || goto :err
"%RT%\python.exe" "%RT%\get-pip.py" --no-warn-script-location || goto :err
del "%RT%\get-pip.py"
"%RT%\python.exe" -m pip install --no-warn-script-location -r "%ROOT%\requirements.txt" || goto :err

echo [5/7] Копируем код кассы в app...
for %%D in (orders config templates static voice) do (
    xcopy "%ROOT%\%%D" "%APP%\%%D\" /e /i /q /y >nul
)
copy "%ROOT%\manage.py"   "%APP%\" >nul
copy "%ROOT%\server.py"   "%APP%\" >nul
copy "%BUILD%run_kiosk.bat"    "%APP%\" >nul
copy "%BUILD%start_hidden.vbs" "%APP%\" >nul
rem чистим кэши питона из app
for /r "%APP%" %%F in (*.pyc) do del "%%F" >nul 2>&1
for /d /r "%APP%" %%F in (__pycache__) do rmdir /s /q "%%F" >nul 2>&1

if not exist "%APP%\voice\ru\0.wav" (
    echo [!] ВНИМАНИЕ: в app\voice нет файлов озвучки. Сначала выполните:
    echo       python tools\build_voice.py
    echo     затем пересоберите. Касса соберётся, но без звука.
)

echo [6/7] Собираем статику (WhiteNoise будет её отдавать)...
pushd "%APP%"
set "BILAL_SECRET_KEY=build-only-key"
"%RT%\python.exe" manage.py collectstatic --noinput || (popd & goto :err)
popd

echo [7/7] Готово. Папка сборки: %DIST%
echo   Теперь соберите установщик: откройте build\installer.iss в Inno Setup и нажмите Compile.
goto :eof

:err
echo.
echo [ОШИБКА] Сборка прервана. См. сообщение выше.
exit /b 1
