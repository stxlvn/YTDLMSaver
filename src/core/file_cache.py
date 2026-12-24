"""Telegram file_id cache: a file sent once is re-sent without downloading."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

CACHE_FILE = str(Path(__file__).resolve().parents[2] / "telegram_file_cache.json")
# Без границы файл растёт вечно: одна запись на каждый когда-либо скачанный
# url+action+качество, и каждое обновление перечитывает/переписывает весь
# файл целиком - со временем каждая загрузка тратит всё больше на I/O кеша.
_CACHE_MAX_ENTRIES = 5000
_cache_lock = threading.Lock()


def _read_cache_locked() -> dict:
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_cache_locked(cache: dict) -> None:
    # Атомарная запись через temp-файл + os.replace: конкурентный читатель
    # никогда не увидит частично записанный JSON.
    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(CACHE_FILE), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=4)
        os.replace(tmp_path, CACHE_FILE)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def cache_key(task) -> str:
    return f"{task.url}_{task.action}_{task.format_param}"


def get_cached_file(key: str) -> dict | None:
    with _cache_lock:
        entry = _read_cache_locked().get(key)
    return entry if entry and entry.get("file_id") else None


def remember_file(key: str, entry: dict) -> None:
    # Держит lock на весь read-modify-write, иначе два параллельных
    # воркера, сохраняющих разные ключи почти одновременно, теряют
    # запись друг друга (оба прочитали кеш до того, как другой его записал).
    with _cache_lock:
        cache = _read_cache_locked()
        cache[key] = entry
        while len(cache) > _CACHE_MAX_ENTRIES:
            cache.pop(next(iter(cache)))
        try:
            _write_cache_locked(cache)
        except Exception as exc:
            logger.error("Ошибка сохранения кеша файлов: %s", exc)
