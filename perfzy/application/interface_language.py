"""Translate the desktop UI without changing collection or recording data."""

import json
from pathlib import Path
import re

from PySide6.QtCore import QCoreApplication, QObject, Property, QSettings, QTranslator, Signal, Slot

from ..runtime_paths import RESOURCE_ROOT


_PLACEHOLDER = re.compile(r"%([1-9]\d*)")


class _EnglishTranslator(QTranslator):
    def __init__(self, strings, parent):
        super().__init__(parent)
        self.strings = strings

    def isEmpty(self):
        return not self.strings

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        return self.strings.get(sourceText)


def _status_formats(formats):
    """Match complete status messages and keep paths, counts and names intact."""
    for source, translation in formats.items():
        parts = _PLACEHOLDER.split(source)
        expression = re.escape(parts[0])
        for index in range(1, len(parts), 2):
            expression += f"(?P<value{parts[index]}>.*?)" + re.escape(parts[index + 1])
        yield re.compile(expression), translation


class InterfaceLanguage(QObject):
    languageChanged = Signal()

    def __init__(self, engine, settings_path: Path):
        super().__init__(engine)
        self._engine = engine
        self._settings = QSettings(str(settings_path), QSettings.IniFormat)
        catalog = RESOURCE_ROOT / "assets" / "i18n" / "en.json"
        with catalog.open(encoding="utf-8") as stream:
            translations = json.load(stream)
        self._translator = _EnglishTranslator(translations["strings"], self)
        self._formats = tuple(_status_formats(translations.get("formats", {})))
        self._language = "en" if self._settings.value("appearance/language") == "en" else "zh_CN"
        if self._language == "en":
            QCoreApplication.installTranslator(self._translator)

    @Property(str, notify=languageChanged)
    def language(self):
        return self._language

    @Slot(str)
    def setLanguage(self, language):
        if language not in {"zh_CN", "en"} or language == self._language:
            return
        self._settings.setValue("appearance/language", language)
        self._settings.sync()
        self._language = language
        if language == "en":
            QCoreApplication.installTranslator(self._translator)
        else:
            QCoreApplication.removeTranslator(self._translator)
        self._engine.retranslate()
        self.languageChanged.emit()

    @Slot(str, result=str)
    def displayText(self, source):
        if self._language != "en" or not source:
            return source
        return self._translate_status(source)

    def _translate_status(self, source):
        translated = self._translator.strings.get(source)
        if translated is not None:
            return translated
        if source.isascii():
            return source
        for pattern, translation in self._formats:
            match = pattern.fullmatch(source)
            if match is not None:
                return _PLACEHOLDER.sub(lambda part: match.group("value" + part[1]), translation)
        if "\n" in source:
            return "\n".join(self._translate_status(line) for line in source.split("\n"))
        if " · " in source:
            return " · ".join(self._translate_status(part) for part in source.split(" · "))
        return source
