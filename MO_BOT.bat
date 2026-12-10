@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Chay CAI_BOT.bat truoc.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\pythonw.exe" (
  echo Khong tim thay Python khong console. Chay lai CAI_BOT.bat.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" app.py
