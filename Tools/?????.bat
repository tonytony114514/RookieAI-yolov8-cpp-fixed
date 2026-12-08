@echo off
setlocal
title RookieAI Remote - Firewall Rule

REM ============================================================
REM  Add an inbound firewall rule for the phone remote panel.
REM  Must run as Administrator - this script re-launches itself
REM  with a UAC prompt if needed.
REM ============================================================

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator rights...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

set PORT=8765
set RULE=RookieAI Remote

echo.
echo Removing old rule (if any)...
netsh advfirewall firewall delete rule name="%RULE%" >nul 2>&1

echo Adding rule: %RULE%  TCP %PORT%  (inbound, allow)
netsh advfirewall firewall add rule name="%RULE%" dir=in action=allow protocol=TCP localport=%PORT% profile=private,domain

if %errorlevel% equ 0 (
    echo.
    echo [OK] Firewall rule added.
    echo Now restart RookieAI and open the address shown in the title bar
    echo from your phone (same Wi-Fi).
) else (
    echo.
    echo [FAILED] Could not add the rule. Run this file as Administrator.
)

echo.
pause
