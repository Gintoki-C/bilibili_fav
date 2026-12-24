@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Keep this script in the project folder together with .venv.
    echo.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" bilibili_fav_web.py %*
echo.
pause
