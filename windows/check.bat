@echo off
rem Double-click to re-run the tests and the model check.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0check.ps1"
pause
