"""Small helpers shared by everything that downloads and sends files."""
from __future__ import annotations

import logging
from pathlib import Path

from ..utils.i18n import i18n
from ..utils.message_templates import rich_paragraphs
from ..utils.ui_manager import get_ui_manager
from .user_stats import get_stats_manager

logger = logging.getLogger(__name__)


def format_file_size(size_bytes: float | None) -> str:
    if size_bytes is None:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size_bytes < 1024.0:
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.2f} PB"


# --- Сообщение о статусе. В группах (silent_mode) его нет, а в личке оно
# вторично: если Telegram не дал его обновить, загрузка всё равно идёт дальше.

def show_message(task, bot, text: str) -> None:
    if task.silent_mode:
        return
    try:
        bot.edit_rich_message_text(rich_paragraphs(text), task.chat_id, task.message_id)
    except Exception as exc:
        logger.debug("Не удалось обновить статус задачи %s: %s", task.task_id, exc)


def show_status(task, bot, key: str, /, **params) -> None:
    show_message(task, bot, i18n.get(task.chat_id, key, **params))


def delete_status(task, bot) -> None:
    if task.silent_mode:
        return
    try:
        bot.delete_message(task.chat_id, task.message_id)
    except Exception as exc:
        logger.debug("Не удалось удалить статус задачи %s: %s", task.task_id, exc)


def send_extra_text(task, bot, caption_tail: str = "", description: str | None = None) -> None:
    """What did not fit into the caption: its tail and the full description."""
    blocks = [
        f"<p>{caption_tail}</p>" if caption_tail else "",
        get_ui_manager().format_description_block(task.chat_id, description),
    ]
    for block in filter(None, blocks):
        try:
            bot.send_rich_message(task.chat_id, block, message_thread_id=task.message_thread_id)
        except Exception as exc:
            logger.warning("Не удалось отправить описание задачи %s: %s", task.task_id, exc)


def record_download_success(chat_id, action=None, file_size_mb=0.0) -> None:
    try:
        get_stats_manager().record_download(chat_id, action=action, file_size_mb=file_size_mb)
    except Exception as exc:
        logger.error("Ошибка при записи статистики загрузки: %s", exc)


def record_failed_download(chat_id) -> None:
    try:
        get_stats_manager().record_failed_download(chat_id)
    except Exception as exc:
        logger.error("Ошибка при записи неуспешной загрузки: %s", exc)


def ensure_task_work_dir(task, temp_dir) -> Path:
    # Папка своя у каждой задачи: видео одного плейлиста делят message_id.
    # handle_download_task удаляет её по task.work_dir, чем бы ни кончилось.
    work_dir = Path(temp_dir) / f"{task.chat_id}_{task.task_id}"
    work_dir.mkdir(parents=True, exist_ok=True)
    task.work_dir = str(work_dir)
    return work_dir


def describe_work_dir(work_dir: Path) -> str:
    if not work_dir.exists():
        return "<missing>"
    return ", ".join(sorted(path.name for path in work_dir.iterdir())) or "<empty>"


def find_completed_files(work_dir: Path) -> list[Path]:
    return [path for path in work_dir.glob("*") if path.is_file() and not path.name.startswith(".")]
