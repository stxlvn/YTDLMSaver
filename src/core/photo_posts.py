"""Photo posts and carousels: Instagram (gallery-dl) and TikTok (TikWM)."""
from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

from aiogram.types import BufferedInputFile, InputMediaPhoto, InputMediaVideo

import config

from ..utils.errors import UserFacingError
from ..utils.message_templates import MessageTemplate
from .download_support import (
    delete_status,
    ensure_task_work_dir,
    record_download_success,
    send_extra_text,
    show_status,
)
from .tiktok_photo_handler import download_tiktok_photos

logger = logging.getLogger(__name__)

_VIDEO_SUFFIXES = {".mp4", ".mov", ".webm"}
_MEDIA_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"} | _VIDEO_SUFFIXES
# Telegram accepts at most 10 items in one media group.
_ALBUM_LIMIT = 10
_GALLERY_DL_TIMEOUT = 45


def download_and_send_tiktok_photos(task, bot, temp_dir) -> None:
    work_dir = ensure_task_work_dir(task, temp_dir)
    show_status(task, bot, "status_dl_photos", source="TikTok")
    _send_album(task, bot, download_tiktok_photos(task.url, work_dir))


def download_and_send_instagram_photos(task, bot, temp_dir) -> None:
    work_dir = ensure_task_work_dir(task, temp_dir)
    show_status(task, bot, "status_dl_photos", source="Instagram")
    _run_gallery_dl(task.url.split("?")[0], work_dir)

    files = sorted(
        path for path in work_dir.rglob("*") if path.is_file() and path.suffix.lower() in _MEDIA_SUFFIXES
    )
    if not files:
        raise UserFacingError("err_ig_not_found", detail="gallery-dl returned no media")

    show_status(task, bot, "status_send_photos")
    _send_album(task, bot, files)


def _run_gallery_dl(url: str, work_dir: Path) -> None:
    command = [str(Path(sys.executable).with_name("gallery-dl")), "--directory", str(work_dir)]
    # gallery-dl, like yt-dlp, saves its jar back into the file it was given, so
    # it gets the scratch copy: a killed session must not erase the master login.
    cookie_file = config.cookie_ydl_opts().get("cookiefile")

    attempts = [[]]
    if cookie_file:
        attempts.insert(0, ["--cookies", cookie_file])

    error = ""
    for cookie_args in attempts:
        logger.info("Пробуем gallery-dl (cookies: %s): %s", "да" if cookie_args else "нет", url)
        try:
            completed = subprocess.run(
                [*command, *cookie_args, url],
                capture_output=True,
                text=True,
                timeout=_GALLERY_DL_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            error = f"no answer from Instagram in {_GALLERY_DL_TIMEOUT} s"
        else:
            if completed.returncode == 0:
                return
            error = completed.stderr.strip()
        logger.warning("gallery-dl не справился: %s", error)

    raise UserFacingError("err_ig_blocked", detail=f"gallery-dl failed: {error}")


def _send_album(task, bot, files: list[Path]) -> None:
    caption, caption_tail = MessageTemplate.split_caption(
        MessageTemplate.format_caption(task.info.get("title"), task.info.get("description"))
    )
    total_size = sum(path.stat().st_size for path in files)

    for offset in range(0, len(files), _ALBUM_LIMIT):
        chunk = files[offset:offset + _ALBUM_LIMIT]
        is_first = offset == 0
        common = {
            "message_thread_id": task.message_thread_id,
            "reply_to_message_id": task.reply_to_id if is_first else None,
            "timeout": 600,
        }
        if len(chunk) == 1:
            _send_single(task, bot, chunk[0], caption if is_first else None, common)
        else:
            media = [
                _album_item(path, caption if is_first and index == 0 else None)
                for index, path in enumerate(chunk)
            ]
            bot.send_media_group(task.chat_id, media, **common)

    send_extra_text(task, bot, caption_tail)
    record_download_success(task.chat_id, action=task.action, file_size_mb=total_size / (1024 * 1024))
    delete_status(task, bot)


def _send_single(task, bot, path: Path, caption: str | None, common: dict) -> None:
    if path.suffix.lower() in _VIDEO_SUFFIXES:
        bot.send_video(
            task.chat_id, str(path), caption=caption, parse_mode="HTML", supports_streaming=True, **common
        )
    else:
        bot.send_photo(task.chat_id, str(path), caption=caption, parse_mode="HTML", **common)


def _album_item(path: Path, caption: str | None) -> InputMediaPhoto | InputMediaVideo:
    media_class = InputMediaVideo if path.suffix.lower() in _VIDEO_SUFFIXES else InputMediaPhoto
    return media_class(
        media=BufferedInputFile(path.read_bytes(), filename=path.name),
        caption=caption,
        parse_mode="HTML" if caption else None,
    )
