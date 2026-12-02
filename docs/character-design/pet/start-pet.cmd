@echo off
rem Starts the XiaoQing desktop pet.  Edition, size and quit are in the tray icon menu.
rem On this machine electron.exe started from inside the project folder is blocked, while the same
rem file copied elsewhere starts, so the pet runs from a copy under %LOCALAPPDATA%\xiaoqing-pet.
setlocal
cd /d "%~dp0"
set "DIST=%~dp0node_modules\electron\dist"
if not exist "%DIST%\electron.exe" (
  echo Electron is missing. In this folder run:
  echo   npm install
  echo   node node_modules\electron\install.js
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
:launch
start "" "%RUNTIME%\electron.exe" "%~dp0."
