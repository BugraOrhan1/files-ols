# -*- mode: python ; coding: utf-8 -*-
# Reproducible onedir build: one OLSTuner.exe plus its bundled runtime.
# py-ols (GPLv3) is deliberately NOT bundled; it is only needed for
# "Bibliotheek bijwerken" and is loaded from a user-supplied folder.
import os

from PyInstaller.utils.hooks import collect_submodules

# numpy loads parts of itself from C code, which the analysis does not see. Without them the import fails in the
# built app and everything silently runs the slow way (found 17 Dec 2026). `OLSTuner.exe packages` shows "numpy".
NUMPY = [name for name in collect_submodules("numpy") if not any(
    part in name for part in (".tests", ".testing", ".f2py", ".distutils", "conftest", "_pyinstaller", "_examples"))]

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

a = Analysis(
    [os.path.join(ROOT, "packaging", "ols_tuner_entry.py")],
    pathex=[ROOT],
    hiddenimports=["ols_platform.reader", "ols_platform.tuning.__main__", *NUMPY],
    excludes=["ols_reader", "pytest", "matplotlib"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OLSTuner",
    console=False,
    disable_windowed_traceback=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="OLSTuner")
