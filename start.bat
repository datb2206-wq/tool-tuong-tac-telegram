@echo off
chcp 65001 >nul
title Telegram CRM ^& AI Copilot
cd /d "%~dp0"

set "PORT=8000"

echo ============================================================
echo   Telegram Multi-Account CRM ^& AI Support Copilot
echo ============================================================
echo.

rem --- Kiem tra Python ---
where python >nul 2>nul
if errorlevel 1 (
  echo [LOI] Khong tim thay Python. Hay cai Python 3.11+ tu python.org
  echo       va nho tick "Add Python to PATH" khi cai.
  pause
  exit /b 1
)

rem --- Tao moi truong ao lan dau ---
if not exist ".venv\Scripts\python.exe" (
  echo [SETUP] Lan dau chay: tao moi truong ao .venv ...
  python -m venv .venv
  if errorlevel 1 ( echo [LOI] Khong tao duoc .venv & pause & exit /b 1 )
  echo [SETUP] Cai thu vien can thiet ^(co the mat vai phut^) ...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 ( echo [LOI] Cai thu vien that bai & pause & exit /b 1 )
  echo [SETUP] Hoan tat cai dat.
  echo.
)

rem --- Neu server da chay (cong %PORT% dang mo) thi chi mo trinh duyet ---
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"
if not errorlevel 1 (
  echo [INFO] Server da chay san tren cong %PORT%. Mo trinh duyet...
  start "" "http://127.0.0.1:%PORT%"
  echo        ^(Khong khoi dong them server moi de tranh trung lap.^)
  timeout /t 3 >nul
  exit /b 0
)

rem --- Mo trinh duyet sau 4 giay roi chay server ---
echo [START] Dang khoi dong server tren http://127.0.0.1:%PORT% ...
echo         Dong cua so nay ^(hoac Ctrl+C^) de tat server.
start "" cmd /c "timeout /t 4 >nul & start """" ""http://127.0.0.1:%PORT%"""
set "CRM_PORT=%PORT%"
".venv\Scripts\python.exe" main.py

echo.
echo [INFO] Server da dung.
pause
