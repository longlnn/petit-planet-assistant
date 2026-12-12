# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building PetitPlanetAssistant (--onedir for fast launch & minimal Defender false positives)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "config" / "default_config.json"), "config"),
    (str(ROOT / "config" / "seed_companion_data.json"), "config"),
    (str(ROOT / "src" / "petit_assistant" / "web" / "static"), "web/static"),
    (str(ROOT / "templates_builtin"), "templates_builtin"),
]

hiddenimports = [
    "cv2",
    "numpy",
    "mss",
    "PIL",
    "winsound",
] + collect_submodules("petit_assistant")

binaries = []

# Bundle RapidOCR models, configs & ONNXRuntime native DLLs automatically if installed
try:
    datas += collect_data_files("rapidocr_onnxruntime")
    binaries += collect_dynamic_libs("onnxruntime")
    hiddenimports += collect_submodules("rapidocr_onnxruntime")
    hiddenimports += ["onnxruntime", "onnxruntime.capi._pybind_state"]
except Exception:
    pass

# Bundle MaaFramework (`MaaFw`) native C++ DLLs (MaaFramework.dll, MaaToolkit.dll, etc.) & Python bindings
try:
    _maa_datas, _maa_binaries, _maa_hidden = collect_all("maa")
    datas += _maa_datas
    binaries += _maa_binaries
    hiddenimports += _maa_hidden
except Exception:
    pass

a = Analysis(
    [str(ROOT / "launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "matplotlib", "scipy", "pandas", "tkinter", "_tkinter"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PetitPlanetAssistant",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    uac_admin=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(ROOT / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PetitPlanetAssistant",
)
