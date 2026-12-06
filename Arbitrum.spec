# -*- mode: python ; coding: utf-8 -*-
"""
Единственный spec для сборки «Арбитрум».

Было четыре разных spec-файла с абсолютными путями E:\\ и разными именами —
собрать релиз на другой машине было нельзя. Здесь:
  * только относительные пути (SPECPATH);
  * in-data только assets (код и так попадает в PYZ);
  * явные excludes, чтобы не тащить matplotlib/pandas/IPython;
  * upx выключен (UPX на Qt6-DLL ломает загрузку и пугает антивирусы).
"""

from PyInstaller.utils.hooks import collect_all

APP_NAME = "Arbitrum"
COLLECT_NAME = "ArbitrumApp"   # имя каталога, которое ждёт installer.iss

datas = [(f"{SPECPATH}/assets", "assets")]
binaries = []
hiddenimports = ["pymorphy3", "pymorphy3_dicts_ru"]

# rapidocr_onnxruntime грузит подпакеты (ch_ppocr_v3_det/rec, ch_ppocr_v2_cls)
# через importlib, а конфиг и модели читает с диска: без collect_all собранный
# exe падает на первом же распознавании. pypdfium2 несёт нативную pdfium.dll,
# а playwright — Node-драйвер и подмодули для работы с kad.arbitr.ru.
for package in ("pymorphy3_dicts_ru", "docx", "rapidocr_onnxruntime", "pypdfium2", "playwright"):
    collected = collect_all(package)
    datas += collected[0]
    binaries += collected[1]
    hiddenimports += collected[2]

# numpy исключать нельзя: он нужен onnxruntime/opencv для распознавания паспорта.
# torch/tensorflow не нужны — их случайно подтягивает onnxruntime, если они стоят в системе.
EXCLUDES = [
    "PyQt5", "PyQt6",
    "tkinter", "_tkinter",
    "matplotlib", "pandas", "scipy",
    "torch", "torchvision", "torchaudio", "tensorflow", "tensorboard",
    "IPython", "jedi", "zmq", "nbformat", "jsonschema",
    "pytest", "unittest", "pydoc", "test",
]

a = Analysis(
    [f"{SPECPATH}/main.py"],
    pathex=[SPECPATH],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=1,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=f"{SPECPATH}/assets/app_icon.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=COLLECT_NAME,
)
