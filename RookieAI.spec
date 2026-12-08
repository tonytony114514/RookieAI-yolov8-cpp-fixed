# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules
from PyInstaller.utils.hooks import collect_all

datas = [('UI', 'UI'), ('Model', 'Model'), ('new', 'new'), ('Module', 'Module'), ('Utils', 'Utils'), ('customLib', 'customLib'), ('DLLs', 'DLLs'), ('images', 'images'), ('Tools', 'Tools'), ('yolov8n.pt', '.'), ('__version__', '.'), ('README.md', '.'), ('Parameter_explanation.md', '.'), ('Announcement.md', '.'), ('CHANGELOG.md', '.')]
binaries = []
hiddenimports = ['ultralytics', 'cv2', 'mss', 'PyQt5', 'PyQt5.uic', 'PyQt5.QtCore', 'PyQt5.QtGui', 'PyQt5.QtWidgets', 'win32api', 'win32con', 'pyautogui', 'torch', 'numpy', 'PIL', 'psutil', 'pynput', 'dxcam', 'chardet', 'requests', 'onnx', 'onnxruntime']
hiddenimports += collect_submodules('ultralytics')
hiddenimports += collect_submodules('torch')
tmp_ret = collect_all('ultralytics')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('PyQt5')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['run_app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PyQt6', 'PySide6', 'PySide2', 'PyQt4', 'shiboken2', 'shiboken6'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='RookieAI',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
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
    upx=True,
    upx_exclude=[],
    name='RookieAI',
)
