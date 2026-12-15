@echo off
setlocal
cd /d "%~dp0"
set "DEM_COMMAND_AI_ENABLED=1"
set "DEM_COMMAND_AI_PROVIDER=ollama"
if not defined DEM_COMMAND_AI_MODEL set "DEM_COMMAND_AI_MODEL=qwen3:4b"
call MO_BOT.bat
