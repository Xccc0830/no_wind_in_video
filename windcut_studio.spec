# -*- mode: python ; coding: utf-8 -*-
from __future__ import annotations

import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

project_root = Path(SPECPATH).resolve()

datas: list[tuple[str, str]] = []
binaries: list[tuple[str, str]] = []
hiddenimports: list[str] = [
    "scipy._lib.messagestream",
    "scipy.special._cdflib",
]

# 僅收集符合商業授權合規（BSD / MIT / Apache-2.0）之必要套件，嚴格排除 GPLv3 套件
for pkg_name in ("soundfile", "sounddevice", "sherpa_onnx"):
    if importlib.util.find_spec(pkg_name) is not None:
        pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg_name)
        datas += pkg_datas
        binaries += pkg_bins
        hiddenimports += pkg_hidden

# 若環境中有安裝 onnxruntime（含 DirectML 版本），一併自動收集
for ort_pkg in ("onnxruntime", "onnxruntime_directml"):
    if importlib.util.find_spec(ort_pkg) is not None:
        ort_datas, ort_bins, ort_hidden = collect_all(ort_pkg)
        datas += ort_datas
        binaries += ort_bins
        hiddenimports += ort_hidden

# 若開發者自行放入 LGPL 共享版 FFmpeg 於 bin/，則一併收編（包括 .dll）
bin_dir = project_root / "bin"
if bin_dir.is_dir():
    for bin_file in bin_dir.iterdir():
        if bin_file.is_file() and bin_file.name != ".gitkeep":
            binaries.append((str(bin_file), "bin"))

# 自動收編 models/ 內所有 ONNX 模型（含 dpdfnet2_48khz_hr.onnx）
models_dir = project_root / "models"
if models_dir.is_dir():
    for model_file in models_dir.iterdir():
        if model_file.is_file() and model_file.suffix.lower() == ".onnx":
            datas.append((str(model_file), "models"))

# 自動收編 assets、legal 與 i18n 資源目錄
for folder_name in ("assets", "legal", "i18n"):
    folder_path = project_root / folder_name
    if folder_path.is_dir():
        for item in folder_path.iterdir():
            if item.is_file():
                datas.append((str(item), folder_name))

icon_file = project_root / "assets" / "windcut.ico"
icon_arg = str(icon_file) if icon_file.is_file() else None

version_file = project_root / "version_info.txt"
version_arg = str(version_file) if version_file.is_file() else None

a = Analysis(
    [str(project_root / "main.py")],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pedalboard"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="WindCutStudio",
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
    icon=icon_arg,
    version=version_arg,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="WindCutStudio",
)
