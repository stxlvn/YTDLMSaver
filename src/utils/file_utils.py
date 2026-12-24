import json
import logging
import os
import shutil
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)


def sanitize_filename(name):
    bad = '<>:"/\\|?*\n\r\t'
    return "".join("_" if c in bad else c for c in name).strip()


def write_json_atomic(path, data) -> None:
    """Через temp-файл + os.replace: читатель (и бот после сбоя) никогда не
    увидит частично записанный JSON."""
    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def cleanup_old_files(temp_dir):
    try:
        temp_path = Path(temp_dir)
        if not temp_path.exists():
            return

        for entry in temp_path.iterdir():
            try:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
            except Exception as exc:
                logger.warning("Не удалось очистить %s: %s", entry, exc)
    except Exception as exc:
        logger.error("Ошибка при очистке временных файлов: %s", exc)


def ensure_temp_dir(temp_dir):
    os.makedirs(temp_dir, exist_ok=True)
