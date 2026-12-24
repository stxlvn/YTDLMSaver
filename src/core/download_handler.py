"""Entry point of a download task: picks the pipeline and reports the outcome."""
from __future__ import annotations

import html
import logging
import os
import shutil
from pathlib import Path

from ..utils.admin_notifier import notify_admins
from ..utils.errors import DownloadCancelledError, UserFacingError, describe_error
from ..utils.ffmpeg_handler import has_ffmpeg
from ..utils.i18n import Text
from ..utils.message_templates import AUDIO_QUALITY, MessageTemplate, video_quality
from .access import ensure_file_fits
from .download_support import (
    delete_status,
    ensure_task_work_dir,
    record_failed_download,
    send_extra_text,
    show_message,
    show_status,
)
from .file_cache import cache_key, get_cached_file, remember_file
from .file_sender import send_file_with_retry
from .formats import get_download_variants
from .media_assets import (
    convert_to_gif_and_send,
    download_and_send_subtitles,
    download_and_send_thumbnail,
)
from .photo_posts import download_and_send_instagram_photos, download_and_send_tiktok_photos
from .thumbnail import prepare_video_thumbnail
from .tiktok_photo_handler import download_tiktok_video
from .ytdl_runner import download_first_available

logger = logging.getLogger(__name__)

_VIDEO_ACTIONS = {"best", "medium", "low", "res"}


def handle_download_task(task, bot, temp_dir) -> None:
    pipelines = {
        "subtitles": download_and_send_subtitles,
        "thumbnail": download_and_send_thumbnail,
        "tiktok_photo": download_and_send_tiktok_photos,
        "instagram_photo": download_and_send_instagram_photos,
    }
    try:
        pipelines.get(task.action, _download_and_send_video)(task, bot, temp_dir)
    except Exception as exc:
        if task.cancel_event.is_set():
            return
        _report_failure(task, bot, exc)
        raise
    finally:
        if task.work_dir:
            shutil.rmtree(task.work_dir, ignore_errors=True)


def _report_failure(task, bot, exc: Exception) -> None:
    record_failed_download(task.chat_id)
    logger.exception("Ошибка при скачивании и отправке файла: %s", exc)

    if "ffmpeg" in str(exc).lower():
        notify_admins(
            bot,
            Text(
                "alert_ffmpeg_failed",
                {
                    "chat_id": task.chat_id,
                    "action": task.action,
                    "url": html.escape(task.url),
                    "error": html.escape(str(exc)[-500:]),
                },
            ),
        )
    show_message(task, bot, describe_error(exc, task.chat_id))


def _tiktok_fallback_or_raise(task, work_dir: Path, exc: Exception) -> Path:
    # yt-dlp's TikTok extractor regularly hits TikTok's own anti-bot
    # challenge and fails outright (no client/proxy combination on the
    # yt-dlp side has fixed it) - TikWM (already used for TikTok photo
    # posts) works fine through the same FI proxy, so fall back to it for
    # video too rather than surfacing an error the user can't act on.
    # Only for plain TikTok video actions - not audio/gif/etc, which need
    # postprocessing TikWM's direct download doesn't go through.
    if "tiktok.com" not in task.url.lower() or task.action not in _VIDEO_ACTIONS:
        raise exc

    logger.info("TikTok: yt-dlp упал (%s), пробую TikWM для task_id=%s", exc, task.task_id)
    try:
        file_path, meta = download_tiktok_video(task.url, work_dir)
    except Exception as fallback_exc:
        logger.warning("TikTok: TikWM fallback тоже не удался: %s", fallback_exc)
        raise exc from fallback_exc

    for field in ("title", "duration", "uploader"):
        if not task.info.get(field):
            task.info[field] = meta.get(field)
    return file_path


def _send_from_cache(task, bot, cached: dict) -> bool:
    """Re-send a known file_id; False if Telegram no longer accepts it."""
    show_status(task, bot, "status_cache")

    media_type = cached.get("type", "video")
    width, height = cached.get("width"), cached.get("height")
    quality = AUDIO_QUALITY if media_type == "audio" else video_quality(task.chat_id, width, height)
    caption, caption_tail = MessageTemplate.split_caption(
        MessageTemplate.format_caption(cached.get("title") or task.info.get("title"), quality=quality)
    )
    options = {"caption": caption, "parse_mode": "HTML", "message_thread_id": task.message_thread_id}

    try:
        if media_type == "video":
            duration = cached.get("duration") or task.info.get("duration")
            known = {"width": width, "height": height, "duration": int(duration) if duration else None}
            options.update({name: value for name, value in known.items() if value})
            bot.send_video(task.chat_id, cached["file_id"], supports_streaming=True, **options)
        elif media_type == "audio":
            bot.send_audio(task.chat_id, cached["file_id"], **options)
        else:
            bot.send_document(task.chat_id, cached["file_id"], **options)
    except Exception as exc:
        logger.warning("Кеш устарел или удален: %s. Качаем заново.", exc)
        return False

    send_extra_text(task, bot, caption_tail, cached.get("description") or task.info.get("description"))
    delete_status(task, bot)
    return True


def _download_and_send_video(task, bot, temp_dir) -> None:
    key = cache_key(task)
    cached = get_cached_file(key)
    if cached and _send_from_cache(task, bot, cached):
        logger.info("Мгновенная отправка из кеша по file_id: %s", key)
        return

    if task.action in {"audio", "gif"} and not has_ffmpeg():
        raise UserFacingError("err_ffmpeg_missing", detail="FFmpeg is not installed on the server")

    work_dir = ensure_task_work_dir(task, temp_dir)
    try:
        file_path = download_first_available(
            task, bot, work_dir, get_download_variants(task, str(work_dir / "media"))
        )
    except DownloadCancelledError:
        raise
    except Exception as exc:
        file_path = _tiktok_fallback_or_raise(task, work_dir, exc)

    if task.action == "gif":
        convert_to_gif_and_send(task, file_path, bot)
        return

    ensure_file_fits(os.path.getsize(file_path))
    thumbnail_path = prepare_video_thumbnail(task, work_dir, file_path)
    show_status(task, bot, "status_uploading")

    # Не патчим bot.send_video/send_audio/send_document: bot - общий объект на
    # все воркер-треды DownloadManager, и мутация его методов "на время вызова"
    # гонится с параллельными загрузками (одна задача может откатить патч
    # другой, либо получить чужой file_id в кеш). Вместо этого send_file_with_retry
    # возвращает file_id/type/width/height напрямую.
    sent = send_file_with_retry(task, str(file_path), bot, thumbnail_path)
    if sent.file_id:
        remember_file(
            key,
            {
                "file_id": sent.file_id,
                "type": sent.media_type,
                "title": task.info.get("title") or task.info.get("id") or "video",
                "description": task.info.get("description"),
                "width": sent.width,
                "height": sent.height,
                "duration": sent.duration or task.info.get("duration"),
            },
        )

    send_extra_text(task, bot, sent.caption_tail, task.info.get("description"))
    delete_status(task, bot)
