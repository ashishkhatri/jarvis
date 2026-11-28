@echo off
rem Double-click to unpack, install and test Jarvis. Output is saved to setup-log.txt.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
echo.
echo Finished. You can close this window.
pause
