@echo off
chcp 65001 >nul
setlocal
title 手机投屏 (scrcpy)

REM ============================================================
REM  大视野投屏：电脑鼠标键盘直接玩手机游戏
REM  改下面两个数字可以调整窗口大小（默认 1600x720，横屏手机）
REM ============================================================

set WIN_W=1600
set WIN_H=720
set WIN_TITLE=PhoneMirror

set SCRCPY=%~dp0scrcpy-win64-v5.0.1\scrcpy.exe
set ADB=%~dp0scrcpy-win64-v5.0.1\adb.exe

if not exist "%SCRCPY%" (
    echo [错误] 找不到 scrcpy: %SCRCPY%
    pause
    exit /b 1
)

echo 检查设备...
"%ADB%" devices
echo.

echo 启动投屏（%WIN_W%x%WIN_H%，无边框）
echo 提示：手机要先开「开发者选项 -> USB 调试」，并在弹窗里点「允许」
echo.

"%SCRCPY%" ^
  --window-title=%WIN_TITLE% ^
  --window-width=%WIN_W% ^
  --window-height=%WIN_H% ^
  --window-borderless ^
  --no-audio ^
  --stay-awake ^
  --video-bit-rate=16M

echo.
echo 投屏已退出。
pause
