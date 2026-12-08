@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Build TeleCRM-Copilot.exe ===
if not exist ".venv\Scripts\python.exe" ( echo [LOI] Chua co .venv - chay start.bat truoc & pause & exit /b 1 )
if not exist "core\_license_secret.py" ( echo [LOI] Chua co khoa License - chay: .venv\Scripts\python.exe generate_key.py & pause & exit /b 1 )
".venv\Scripts\python.exe" -m pip install -q pyinstaller
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean TeleCRM-Copilot.spec
if errorlevel 1 ( echo [LOI] Build that bai & pause & exit /b 1 )
echo.
echo [OK] Da tao dist\TeleCRM-Copilot.exe
pause
