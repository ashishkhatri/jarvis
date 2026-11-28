@echo off
rem Save Jarvis's memory to jarvis-backup.zip (to move him to the server).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0backup.ps1"
pause
