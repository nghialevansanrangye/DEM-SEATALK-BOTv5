@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Chay CAI_BOT.bat truoc.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -c "import websocket"
if errorlevel 1 (
  echo Thieu thu vien WebSocket. Chay lai CAI_BOT.bat de cap nhat.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" scripts\setup_seatalk_incoming.py
pause
