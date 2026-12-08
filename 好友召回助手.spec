# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks import collect_dynamic_libs

runtime_assets = [
    'recall.ico', 'sponsor.jpg', 'server_digits.npz', 'victory_mark.png', 'auth_checkbox_empty.png',
    'hand.png', 'hand2.png', 'hand3.png', 'hand4.png', 'hand_battle.png',
    'close_announcement.png', 'close_return_activity.png',
]
datas = [('assets/' + name, 'assets') for name in runtime_assets]
binaries = []
datas += collect_data_files('rapidocr_onnxruntime')
binaries += collect_dynamic_libs('onnxruntime')


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'torch', 'torchvision', 'torchaudio', 'tensorflow', 'matplotlib', 'pandas', 'scipy',
        'IPython', 'onnxruntime.tools', 'onnxruntime.quantization', 'onnxruntime.transformers',
        'tkinter', '_tkinter',
        'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.QtWebChannel',
        'PySide6.Qt3DCore', 'PySide6.Qt3DRender', 'PySide6.Qt3DInput', 'PySide6.Qt3DLogic',
        'PySide6.QtMultimedia', 'PySide6.QtMultimediaWidgets', 'PySide6.QtQuick', 'PySide6.QtQml',
        'PySide6.QtNetwork', 'PySide6.QtSql', 'PySide6.QtPdf', 'PySide6.QtCharts',
        'PySide6.QtOpenGL', 'PySide6.QtOpenGLWidgets', 'PySide6.QtPrintSupport',
        'PySide6.QtTest', 'PySide6.QtXml', 'PySide6.QtDBus', 'PySide6.QtDesigner',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='好友召回助手',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/recall.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='好友召回助手',
)
