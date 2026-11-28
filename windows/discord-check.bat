@echo off
rem Connect Jarvis to Discord (authorize once) and watch your mute state for a minute.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0discord-check.ps1"
pause
