@echo off
rem Cleanup old Windows auto-start tasks only; does not stop the running bot.
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\disable_always_on.ps1"
pause
