@echo off
rem Double-click to import the newest calendar export in this folder, or drag a .zip/.ics onto this file.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0import-calendar.ps1" "%~1"
pause
