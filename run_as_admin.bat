@echo off
rem ============================================================
rem  以管理员身份启动 RookieAI（会弹 UAC）
rem  游戏若以管理员运行而本程序不是，Windows UIPI 会丢弃注入的
rem  鼠标输入，表现为「只有鼠标在软件窗口里才有反应」。
rem ============================================================
chcp 65001 >nul
cd /d "%~dp0"

set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

"%PY%" "%~dp0Tools\run_app_admin.py"
if errorlevel 1 pause
