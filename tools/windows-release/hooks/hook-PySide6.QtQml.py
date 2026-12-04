from pathlib import PurePosixPath

from PyInstaller.utils.hooks.qt import add_qt6_dependencies, pyside6_library_info

# PerfZY imports Qt Quick, Controls, Layouts and Window from the Essentials wheel.
# These roots also cover their QtQml, effects, templates and style dependencies.
qml_modules = {"Qt", "QtCore", "QtQml", "QtQuick", "QtQuickControls2"}

def used_module(entry):
    _, destination = entry
    parts = PurePosixPath(destination.replace("\\", "/")).parts
    return any(
        parts[index + 1] in qml_modules
        for index, part in enumerate(parts[:-1])
        if part == "qml"
    )

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
qml_binaries, qml_datas = pyside6_library_info.collect_qtqml_files()
binaries.extend(filter(used_module, qml_binaries))
datas.extend(filter(used_module, qml_datas))
