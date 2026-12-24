"""Interface texts: locales.json holds every string a user can see."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from .file_utils import write_json_atomic

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
LANG_FILE = str(_PROJECT_ROOT / "user_langs.json")
LOCALES_FILE = str(_PROJECT_ROOT / "locales.json")
DEFAULT_LANG = "ru"


@dataclass(frozen=True)
class Text:
    """A locales.json key that is translated later, once the reader is known."""

    key: str
    params: dict = field(default_factory=dict)

    def render(self, chat_id) -> str:
        return i18n.get(chat_id, self.key, **self.params)


class I18nManager:
    def __init__(self, locales_file: str = LOCALES_FILE, lang_file: str = LANG_FILE):
        self._lang_file = lang_file
        with open(locales_file, "r", encoding="utf-8") as f:
            self.locales: dict[str, dict[str, str]] = json.load(f)

        self.user_langs: dict[str, str] = {}
        if os.path.exists(lang_file):
            with open(lang_file, "r", encoding="utf-8") as f:
                self.user_langs = json.load(f)

    @property
    def languages(self) -> tuple[str, ...]:
        return tuple(self.locales)

    def set_lang(self, chat_id, lang: str) -> None:
        if lang not in self.locales:
            raise ValueError(f"Unknown language: {lang!r}")
        self.user_langs[str(chat_id)] = lang
        write_json_atomic(self._lang_file, self.user_langs)

    def has_lang(self, chat_id) -> bool:
        return str(chat_id) in self.user_langs

    def get_lang(self, chat_id) -> str:
        lang = self.user_langs.get(str(chat_id), DEFAULT_LANG)
        return lang if lang in self.locales else DEFAULT_LANG

    # Positional-only, so that a text may have its own {chat_id} or {key}.
    def translate(self, lang: str, key: str, /, **params) -> str:
        text = self.locales.get(lang, {}).get(key)
        if text is None:
            text = self.locales[DEFAULT_LANG].get(key)
        if text is None:
            logger.error("В locales.json нет ключа %s", key)
            return key
        for name, value in params.items():
            text = text.replace(f"{{{name}}}", str(value))
        return text

    def get(self, chat_id, key: str, /, **params) -> str:
        return self.translate(self.get_lang(chat_id), key, **params)


i18n = I18nManager()
