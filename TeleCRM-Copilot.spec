# -*- mode: python ; coding: utf-8 -*-
# Build:  build_exe.bat   (hoặc: .venv\Scripts\python.exe -m PyInstaller --noconfirm --clean TeleCRM-Copilot.spec)
# Kết quả: dist\TeleCRM-Copilot.exe  (1 file duy nhất; data\, sessions\, backups\ tự tạo cạnh file .exe)
# generate_key.py KHÔNG được đóng gói (không import từ main.py và bị loại trừ bên dưới).
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(SPECPATH)

if not os.path.exists(os.path.join(ROOT, "core", "_license_secret.py")):
    raise SystemExit("Thiếu core/_license_secret.py — chạy 'python generate_key.py' một lần trước khi build.")

hiddenimports = (
    collect_submodules("core")
    + collect_submodules("uvicorn")
    + collect_submodules("telethon")
    + collect_submodules("google.genai")
    + ["core._license_secret", "aiosqlite", "socks", "sockshandler", "multipart", "python_multipart",
       "jinja2", "httpx", "websockets", "wsproto", "h11", "anyio._backends._asyncio"]
)

datas = [(os.path.join(ROOT, "templates"), "templates")]
datas += collect_data_files("google.genai")
datas += collect_data_files("certifi")

a = Analysis(
    [os.path.join(ROOT, "main.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["generate_key", "tkinter", "matplotlib", "numpy", "pandas", "PIL", "IPython", "pytest"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TeleCRM-Copilot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,   # giữ cửa sổ console: hiện log, đóng cửa sổ = tắt phần mềm
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
