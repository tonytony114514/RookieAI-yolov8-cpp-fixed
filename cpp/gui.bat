@echo off
setlocal
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 (
  echo [!] run as administrator
  pause
  exit /b 1
)
start "" "%~dp0aisgui.exe"