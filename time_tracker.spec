# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller spec for Time Tracker
# Build with:  py -m PyInstaller time_tracker.spec
#

import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# Include all of pywebview's bundled JS/HTML assets
webview_datas = collect_data_files('webview')

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[
        # dashboard.html is bundled as a read-only asset (served by Flask)
        ('dashboard.html', '.'),
        # pywebview ships internal JS/HTML files it needs at runtime
        *webview_datas,
    ],
    hiddenimports=[
        # pystray Windows backend
        'pystray._win32',
        # pywebview — Windows uses EdgeWebView2 via pythonnet (.NET bridge)
        'webview',
        'webview.platforms.winforms',
        'webview.platforms.edgechromium',
        # pythonnet (.NET / CLR bridge used by pywebview on Windows)
        'clr',
        'clr._clr_helpers',
        # pywin32 components used by tracker / pystray
        'win32api',
        'win32con',
        'win32gui',
        'win32process',
        'win32com',
        'win32com.client',
        'pywintypes',
        # Pillow
        'PIL._tkinter_finder',
        # Flask internals sometimes missed by the hook
        'flask',
        'flask_cors',
        'werkzeug',
        'werkzeug.serving',
        'jinja2',
        'click',
        'itsdangerous',
        # Project modules imported dynamically inside functions
        'sheets_sync',
        'generate_summaries',
        'categories',
        # Google Sheets sync (optional but included so the frozen exe can use it)
        'gspread',
        'google.oauth2.service_account',
        'google.auth',
        'google.auth.transport.requests',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter',
        'matplotlib',
        'numpy',
        'pandas',
        'scipy',
        'IPython',
    ],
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
    name='TimeTracker',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,           # no console window
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # icon='icon.ico',       # uncomment and add a .ico to use a custom icon
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='TimeTracker',      # output: dist/TimeTracker/
)
