@echo off
chcp 65001 >nul
title Tao License Key - TeleCRM Copilot
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [LOI] Chua co .venv - hay chay start.bat 1 lan truoc.
  pause
  exit /b 1
)

:again
cls
echo ============================================================
echo   TAO LICENSE KEY CHO KHACH HANG
echo ============================================================
echo   (Bo trong o nao thi nhan Enter de dung gia tri mac dinh)
echo.
set "CUSTOMER="
set "DAYS="
set "MACHINE="
set "COUNT="
set /p "CUSTOMER=Ten khach hang / ghi chu       : "
set /p "DAYS=So ngay su dung (trong = vinh vien): "
set /p "MACHINE=Ma may cua khach (trong = moi may)   : "
set /p "COUNT=So luong key (mac dinh 1)       : "
if "%COUNT%"=="" set "COUNT=1"

set "ARGS=--count %COUNT%"
if not "%DAYS%"=="" set "ARGS=%ARGS% --days %DAYS%"
if not "%MACHINE%"=="" set "ARGS=%ARGS% --machine %MACHINE%"

echo.
echo ---------------------- KEY DA TAO ----------------------
".venv\Scripts\python.exe" generate_key.py %ARGS% --customer "%CUSTOMER%"
echo --------------------------------------------------------
echo   Boi den key va nhan chuot phai de copy, gui cho khach.
echo   Tat ca key da duoc luu vao licenses_issued.csv
echo.
set "AGAIN="
set /p "AGAIN=Tao tiep? (y = co, Enter = thoat): "
if /i "%AGAIN%"=="y" goto again
