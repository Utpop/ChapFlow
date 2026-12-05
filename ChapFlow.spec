# -*- mode: python ; coding: utf-8 -*-
# 由 build_exe.py 生成（每次打包都会覆盖），不要手改。
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = ['PySide6.QtSvg']
hiddenimports += collect_submodules('ui')


a = Analysis(
    ['src/chapflow_gui.py'],
    pathex=['src'],
    binaries=[],
    datas=[('assets', 'assets')],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'pytest'],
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
    name='ChapFlow',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    # 固定自解包目录，别用系统默认的 %TEMP%（原因见 build_exe.py 的
    # RUNTIME_TMPDIR 注释：火绒会拦「向 Temp 写 PE」，权限也会改 %TEMP% 的值）
    runtime_tmpdir='%USERPROFILE%\\AppData\\LocalLow\\ChapFlow\\Runtime',
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='assets/version_info.txt',
    icon=['assets/chapflow.ico'],
)
