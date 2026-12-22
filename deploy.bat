@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy.ps1" %*
if errorlevel 1 (
    echo.
    echo [ERROR] El deploy local fallo. Revisa el mensaje anterior.
    pause
    exit /b 1
)
