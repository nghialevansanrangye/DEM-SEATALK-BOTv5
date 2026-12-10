@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Chay CAI_BOT.bat truoc.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" scripts\setup_seatalk.py --mode group --group-id MDgxODczMDA3OTMy --test
pause
