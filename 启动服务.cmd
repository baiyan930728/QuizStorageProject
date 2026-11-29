@echo off
chcp 65001 >nul
cd /d "%~dp0"
python backend\control.py start
echo.
pause
