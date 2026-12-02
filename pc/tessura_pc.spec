# -*- mode: python ; coding: utf-8 -*-
# PyInstaller specification for building standalone TessuraPC.exe on Windows.

from pathlib import Path

project_dir = Path(SPECPATH)
tools_dir = project_dir / "tools"
datas = []
if tools_dir.exists() and any(tools_dir.iterdir()):
    datas.append((str(tools_dir), "tools"))

a = Analysis(
    ["tessura_pc/main.py"],
    pathex=[str(project_dir)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "tessura_pc",
        "tessura_pc.archive_parts",
        "tessura_pc.extractor",
        "tessura_pc.gui",
        "tessura_pc.main",
        "tessura_pc.network_qr",
        "tessura_pc.receiver_server",
        "tessura_pc.usb_bridge",
        "tkinter",
        "tkinter.ttk",
        "tkinter.filedialog",
        "tkinter.messagebox",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TessuraPC",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
)
