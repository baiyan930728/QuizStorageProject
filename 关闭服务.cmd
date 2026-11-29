@echo off
chcp 65001 >nul
cd /d "%~dp0"
python backend\control.py stop
echo.
pause
