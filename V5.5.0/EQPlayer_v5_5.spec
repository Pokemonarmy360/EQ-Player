# -*- mode: python ; coding: utf-8 -*-
# EQ Player v5.5 PyInstaller --onedir build spec (keeps Qt6/soxr DLLs replaceable & fast startup)

from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [('icon.ico', '.')]
binaries = []
hiddenimports = [
    'audio_engine', 'audio_ipc', 'dvc_win', 'diagnostics', 'diagnostics_ui',
    'library_db', 'theme', 'tag_editor_ui', 'discord_rpc',
    'multiprocessing.shared_memory', 'sqlite3', 'winreg',
]

# Explicitly bundle soxr, pedalboard, sounddevice, soundfile & miniaudio DLLs/data
for pkg in ('soxr', 'pedalboard', 'sounddevice', 'soundfile', 'miniaudio'):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

block_cipher = None

a = Analysis(
    ['playerV5_5.py'],
    pathex=['.'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'customtkinter', 'matplotlib', 'scipy', 'pandas'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='EQPlayer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon='icon.ico',
    version='version_info.txt',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='EQPlayer',
)