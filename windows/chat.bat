@echo off
rem Double-click to type to Jarvis.
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
cd /d "%~dp0jarvis"
uv run jarvis chat
pause
