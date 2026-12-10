@echo off
setlocal
cd /d "%~dp0"
set "BOT_PY=python"
where py >nul 2>&1
if not errorlevel 1 set "BOT_PY=py -3"
if not exist ".venv\Scripts\python.exe" (
  %BOT_PY% -m venv .venv
  if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -c "import keyring,google_auth_oauthlib,websocket"
if errorlevel 1 goto failed
echo Da cai xong. Bot goi WMS truc tiep, khong can tien ich. Chrome chi hien thi giao dien cu.
echo Chay CAU_HINH_API.bat mot lan de luu thong tin dang nhap WMS.
echo Chay cau hinh Sheet/SeaTalk neu chua co, sau do MO_BOT.bat.
pause
exit /b 0
:failed
echo Cai that bai. Khuyen dung Python 3.12/3.13.
echo Khong xoa thu muc data. Xem README.md.
pause
exit /b 1
