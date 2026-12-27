@echo off
rem Starts the XiaoQing desktop pet.  Edition, size and quit are in the tray icon menu.
rem On this machine electron.exe started from inside the project folder is blocked, while the same
rem file copied elsewhere starts, so the pet runs from a copy under %LOCALAPPDATA%\xiaoqing-pet.
setlocal
cd /d "%~dp0"
set "DIST=%~dp0electron"
set "APP=%~dp0"
if not "%APP:~3%"=="" if "%APP:~-1%"=="\" set "APP=%APP:~0,-1%"
if not exist "%DIST%\electron.exe" (
  echo Build the Windows desktop package first: cd ..\..\live2d ^&^& npm install ^&^& npm run build:desktop
  pause
  exit /b 1
)
set /p VERSION=<"%DIST%\version"
set "RUNTIME=%LOCALAPPDATA%\xiaoqing-pet\electron-%VERSION%"
if not exist "%RUNTIME%\electron.exe" goto copy_runtime
if not exist "%RUNTIME%\resources.pak" goto copy_runtime
goto launch
:copy_runtime
echo Copying Electron %VERSION% to %RUNTIME% ...
robocopy "%DIST%" "%RUNTIME%" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 exit /b 1
:launch
start "" "%RUNTIME%\electron.exe" "%APP%" %*
