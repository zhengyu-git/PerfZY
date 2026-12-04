"""Guard live QML retranslation and startup from a stored language preference."""

from pathlib import Path
import subprocess
import sys


def test_interface_language_retranslates_and_survives_restart(tmp_path):
    result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), str(tmp_path)],
                            capture_output=True, encoding="utf-8", errors="replace", timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def verify(tmp_path):
    # Isolate Qt's global application and translators from other test modules.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from PySide6.QtCore import QCoreApplication, QSettings
    from PySide6.QtQml import QQmlApplicationEngine
    import shiboken6
    from perfzy.application.interface_language import InterfaceLanguage

    app = QCoreApplication.instance() or QCoreApplication([])
    path = tmp_path / "preferences.ini"
    settings = QSettings(str(path), QSettings.IniFormat)
    settings.setValue("appearance/mode", "light")
    settings.sync()

    def open_ui():
        engine = QQmlApplicationEngine()
        language = InterfaceLanguage(engine, path)
        engine.loadData('import QtQml\nQtObject { property string label: qsTr("界面语言") }'.encode())
        root = engine.rootObjects()[0]
        return engine, language, root

    engine, language, root = open_ui()
    try:
        assert root.property("label") == "界面语言"
        language.setLanguage("en")
        assert root.property("label") == "Interface language"
        assert language.displayText("正在查看：测试记录") == "Viewing: 测试记录"
        assert language.displayText("Exact app name: 测试") == "Exact app name: 测试"
    finally:
        shiboken6.delete(engine)
    app.processEvents()

    engine, language, root = open_ui()
    try:
        assert language.language == "en"
        assert root.property("label") == "Interface language"
        language.setLanguage("zh_CN")
        assert root.property("label") == "界面语言"
        settings.sync()
        assert settings.value("appearance/mode") == "light"
        assert settings.value("appearance/language") == "zh_CN"
    finally:
        shiboken6.delete(engine)


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
