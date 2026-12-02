# -*- mode: python ; coding: utf-8 -*-
# PyInstaller specification for building TessuraPC.exe on Windows when ready.
# (Not built yet per project instructions.)

from pathlib import Path

project_dir = Path(SPECPATH)
tools_dir = project_dir / "tools"
datas = []
if tools_dir.exists():
    datas.append((str(tools_dir), "tools"))

a = Analysis(
    ["tessura_pc/main.py"],
    pathex=[str(project_dir)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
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
