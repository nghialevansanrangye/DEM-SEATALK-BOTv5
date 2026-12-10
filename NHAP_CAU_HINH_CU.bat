@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Chay CAI_BOT.bat truoc.
  pause
  exit /b 1
)
set /p "BOT_OLD_DATA=Duong dan thu muc data cua DEM cu: "
".venv\Scripts\python.exe" scripts\migrate_config.py "%BOT_OLD_DATA%"
pause
