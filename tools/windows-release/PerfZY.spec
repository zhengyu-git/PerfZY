import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata, get_package_paths

# Keep the build machine's unrelated DLL directories out of analysis.
windows = Path(os.environ["SystemRoot"])
python = Path(sys.base_prefix)
os.environ["PATH"] = os.pathsep.join(
    str(path) for path in (windows / "System32", windows, python, python / "DLLs")
)

root = Path(SPECPATH).parents[1]
analysis = Analysis(
    [str(root / "app.py")],
    pathex=[str(root)],
    binaries=[(str(root / "tools" / "PresentMon.exe"), "tools")],
    datas=[
        (str(root / "qml"), "qml"),
        (str(root / "assets"), "assets"),
        (str(root / "tools" / "trace_processor_shell.exe"), "tools"),
        (str(root / "tools" / "ue_analysis"), "tools/ue_analysis"),
        (str(root / "tools" / "unity"), "tools/unity"),
        (str(root / "tools" / "gnirehtet"), "tools/gnirehtet"),
        (str(root / "tools" / "windivert"), "tools/windivert"),
        *collect_data_files("pymobiledevice3"),
        *copy_metadata("pymobiledevice3"),
    ],
    hiddenimports=["tools.ios_bridge", "PySide6.QtQuick", "PySide6.QtQuickControls2"],
    hookspath=[str(Path(SPECPATH) / "hooks")],
    excludes=["pytest", "tkinter", "matplotlib"],
)
python_archive = PYZ(analysis.pure)
executable = EXE(
    python_archive,
    analysis.scripts,
    [("X utf8", None, "OPTION")],
    exclude_binaries=True,
    name="PerfZY",
    icon=str(root / "assets" / "perfzy-icon-rounded-v2.ico"),
    console=True,
    # The capture worker and iOS bridge use standard input and output.
    hide_console="hide-early",
    upx=False,
)
# pytun-pmd3 loads this DLL by absolute package-relative path using ctypes.
wintun = Path("wintun/bin/amd64/wintun.dll")
pytun = Path(get_package_paths("pytun_pmd3")[1])
wintun_entry = (str(Path("pytun_pmd3") / wintun), str(pytun / wintun), "BINARY")
bundle = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    [wintun_entry],
    name="PerfZY",
    upx=False,
)
