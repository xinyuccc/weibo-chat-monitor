# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir/console build for Weibo Chat Monitor.

Build with PLAYWRIGHT_BROWSERS_PATH=0 after installing Chromium so Playwright's
package data contains the matching browser binaries. Runtime configuration and
mutable data remain external and are deliberately not listed in ``datas``.
"""

import os

from PyInstaller.utils.hooks import collect_data_files


project_root = os.path.abspath(os.path.join(SPECPATH, os.pardir))
playwright_datas = collect_data_files("playwright")
playwright_datas.append((os.path.join(project_root, ".env.example"), "."))

a = Analysis(
    [os.path.join(project_root, "main.py")],
    pathex=[project_root],
    binaries=[],
    datas=playwright_datas,
    hiddenimports=["ai.auto_reply"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="WeiboChatMonitor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="WeiboChatMonitor",
)
