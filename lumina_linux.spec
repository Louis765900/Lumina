# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Linux — produces dist/lumina/ (one-folder bundle)."""
import os
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

block_cipher = None
APP_NAME = "lumina"

_extra_binaries = []
_rust_bin = "native/lumina_scan/target/release/lumina_scan"
if os.path.exists(_rust_bin):
    _extra_binaries.append((_rust_bin, "native/lumina_scan"))

_extra_datas = [("app/ui/styles.qss", "app/ui"), ("app/ui/assets", "app/ui/assets")]
_plugin_hiddenimports = collect_submodules("app.plugins")
_module_hiddenimports = collect_submodules("app.modules")
_plugin_datas = collect_data_files("app.plugins.carvers", include_py_files=True)
_extra_datas.extend(_plugin_datas)

a = Analysis(
    ["main.py"],
    pathex=[os.path.abspath(".")],
    binaries=_extra_binaries,
    datas=_extra_datas,
    hiddenimports=[
        "PyQt6.QtCore",
        "PyQt6.QtGui",
        "PyQt6.QtWidgets",
        "PyQt6.QtNetwork",
        "PyQt6.sip",
        "psutil",
        "app.core.dedup",
        "app.core.fs_parser",
        "app.core.platform",
        "app.core.native.client",
        "app.core.repair.jpeg_repair",
        "app.core.repair.mp4_repair",
        "app.cli.main",
    ] + _plugin_hiddenimports + _module_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "matplotlib", "numpy", "scipy",
        "pandas", "IPython", "jupyter", "notebook",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)


def _needed(binaries):
    """
    Drop Qt's GTK theme and the kiosk display plugins, then every library that
    only they used: Lumina draws its own widgets, and a second GTK inside the
    program clashes with the one of the system.
    """
    from PyInstaller.depend.bindepend import get_imports

    unwanted = ("libqgtk3", "libqeglfs", "libqlinuxfb", "libqvnc", "egldeviceintegrations")
    # Left to the system, as every AppImage does: its graphics drivers and its
    # font settings need its own version of these.
    system = {"libstdc++.so.6", "libgcc_s.so.1", "libfontconfig.so.1", "libfreetype.so.6"}
    binaries = [
        b for b in binaries if b[0] not in system and not any(word in b[0] for word in unwanted)
    ]
    libraries = {b[0]: b for b in binaries if "/" not in b[0] and b[0].startswith("lib")
                 and not b[0].startswith("libpython")}
    keep, todo = [], [b for b in binaries if b[0] not in libraries]
    while todo:
        entry = todo.pop()
        keep.append(entry)
        if os.path.isfile(entry[1]):
            for name, _path in get_imports(entry[1]):
                if found := libraries.pop(os.path.basename(name), None):
                    todo.append(found)
    return sorted(keep)


a.binaries = _needed(a.binaries)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# One-folder bundle: faster startup than --onefile, simpler to package as
# .deb or AppImage (scripts/package.py). The same program is the command line
# tool: `lumina scan …` (see main.py).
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
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)
