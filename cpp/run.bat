@echo off
setlocal
cd /d "%~dp0"

net session >nul 2>&1
if errorlevel 1 echo [TIP] run as administrator for SendInput into a game

if not exist "ais.exe" (
  echo not built yet, run build.bat first
  pause
  exit /b 1
)

ais.exe --config "..\Data\settings.json" %*

echo.
echo exited
pause
