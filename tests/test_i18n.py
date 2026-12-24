"""locales.json and the code must agree: no missing, dead or hardcoded texts."""
import ast
import json
import re
from pathlib import Path

import pytest

from src.utils import errors
from src.utils.bot_commands import ADMIN_COMMANDS, USER_COMMANDS, build_commands
from src.utils.i18n import LOCALES_FILE, I18nManager, i18n

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [ROOT / "main.py", ROOT / "config.py", *sorted((ROOT / "src").rglob("*.py"))]
LOCALES = json.loads(Path(LOCALES_FILE).read_text(encoding="utf-8"))
KEYS = set(LOCALES["ru"])

LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical"}
CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
# Function -> position of the locale key among its positional arguments.
KEY_POSITION = {"get": 1, "translate": 1, "show_status": 2, "Text": 0, "UserFacingError": 0}
# Keyword arguments of these functions that are not placeholders of the text.
OWN_KEYWORDS = {"detail", "hint"}


def _placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", text))


def _function_name(call: ast.Call) -> str | None:
    return getattr(call.func, "attr", None) or getattr(call.func, "id", None)


def _is_translation(call: ast.Call) -> bool:
    name = _function_name(call)
    if name not in KEY_POSITION:
        return False
    # dict.get() and friends share the name with i18n.get().
    return name not in {"get", "translate"} or getattr(call.func.value, "id", None) == "i18n"


def _translations():
    """(where, key, given placeholders) for every translation with a literal key."""
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not _is_translation(node):
                continue
            position = KEY_POSITION[_function_name(node)]
            key = node.args[position] if len(node.args) > position else None
            if not isinstance(key, ast.Constant):
                continue
            given = {keyword.arg for keyword in node.keywords} - OWN_KEYWORDS
            if _function_name(node) == "Text" and len(node.args) > 1:
                given = {name.value for name in node.args[1].keys}
            yield f"{path.name}:{node.lineno}", key.value, given


@pytest.mark.parametrize("lang", LOCALES)
def test_locale_has_the_same_keys_and_placeholders(lang):
    assert set(LOCALES[lang]) == KEYS
    for key, text in LOCALES[lang].items():
        assert text.strip(), key
        assert _placeholders(text) == _placeholders(LOCALES["ru"][key]), key


def test_translations_do_not_leak_russian():
    for lang in set(LOCALES) - {"ru"}:
        assert [key for key, text in LOCALES[lang].items() if CYRILLIC.search(text)] == []


def test_every_used_key_exists_and_gets_its_placeholders():
    found = list(_translations())
    assert len(found) > 80  # the scan itself still recognises the calls
    for where, key, given in found:
        assert key in KEYS, where
        assert given == _placeholders(LOCALES["ru"][key]), where


def test_no_dead_keys():
    literals = {
        node.value
        for path in SOURCES
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    literals |= {f"cmd_{name}" for name in USER_COMMANDS + ADMIN_COMMANDS}
    assert KEYS - literals == set()


@pytest.mark.parametrize("path", SOURCES, ids=lambda path: path.name)
def test_no_hardcoded_interface_texts(path):
    """Russian in the code is for logs, docstrings and comments only."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    allowed = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            allowed.add(id(node.value))
        if isinstance(node, ast.Call) and _function_name(node) in LOG_METHODS:
            allowed |= {id(child) for child in ast.walk(node)}
    hardcoded = [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and CYRILLIC.search(node.value)
        and id(node) not in allowed
    ]
    assert hardcoded == []


def test_error_rules_point_to_existing_keys():
    for _markers, key, hint in errors._ERROR_RULES:
        assert key in KEYS
        assert hint is None or hint in KEYS


@pytest.mark.parametrize("lang", LOCALES)
def test_command_menu_is_translated(lang):
    commands = build_commands(lang, admin=True)
    assert [command.command for command in commands] == [*USER_COMMANDS, *ADMIN_COMMANDS]
    for command in commands:
        assert command.description == LOCALES[lang][f"cmd_{command.command}"]


def test_language_is_stored_and_unknown_one_falls_back(tmp_path):
    lang_file = tmp_path / "langs.json"
    manager = I18nManager(lang_file=str(lang_file))
    assert manager.get_lang(1) == "ru"

    manager.set_lang(1, "es")
    assert I18nManager(lang_file=str(lang_file)).get_lang(1) == "es"
    with pytest.raises(ValueError):
        manager.set_lang(1, "xx")

    lang_file.write_text('{"1": "xx"}', encoding="utf-8")
    assert I18nManager(lang_file=str(lang_file)).get_lang(1) == "ru"


def test_text_may_have_a_chat_id_of_its_own():
    text = i18n.get(1, "alert_ffmpeg_failed", chat_id=42, action="gif", url="u", error="e")
    assert "42" in text and "{" not in text
