from __future__ import annotations
import html
import logging
import re

import config

from ..core.access import collect_playlist_entries
from ..core.video_info import fetch_video_info_result, run_ydl_with_geo_fallback
from ..utils.errors import describe_error, describe_link_error
from ..utils.i18n import i18n
from ..utils.message_templates import rich_paragraphs
from ..utils.ui_manager import get_ui_manager

logger = logging.getLogger(__name__)

# Без границы один плейлист-ссылка на тысячи видео сразу заливает всю очередь
# и держит её часами при MAX_CONCURRENT_DOWNLOADS=1.
MAX_PLAYLIST_ITEMS = 200


# Универсальный фильтр для ЛЮБЫХ ссылок внутри Telegram
def is_telegram_link(url: str) -> bool:
    return bool(re.match(r'^https?://(t\.me|telegram\.me)/', url))


def _format_duration(seconds) -> str:
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _safe_edit_rich_message_text(bot, html_content: str, chat_id: int, message_id: int, **kwargs) -> bool:
    try:
        bot.edit_rich_message_text(html_content, chat_id, message_id, **kwargs)
        return True
    except Exception as exc:
        logger.warning(
            "Не удалось обновить сообщение статуса (rich) chat_id=%s message_id=%s: %s",
            chat_id,
            message_id,
            exc,
        )
        return False


def queue_playlist_downloads(
    *,
    download_manager,
    chat_id: int,
    message_id: int,
    reply_to_id: int,
    info: dict,
    silent_mode: bool,
    message_thread_id: int | None = None,
) -> int:
    playlist_entries = collect_playlist_entries(info)[:MAX_PLAYLIST_ITEMS]
    queued = 0

    for entry in playlist_entries:
        download_manager.add_task(
            url=entry["resolved_url"],
            chat_id=chat_id,
            message_id=message_id,
            info={
                "id": entry.get("id"),
                "title": entry.get("title") or "video",
                "uploader": entry.get("uploader") or info.get("uploader"),
                "duration": entry.get("duration"),
            },
            action="best",
            reply_to_id=reply_to_id,
            message_thread_id=message_thread_id,
            silent_mode=silent_mode,
        )
        queued += 1

    return queued


def build_playlist_queued_text(chat_id: int, info: dict, queued_count: int) -> str:
    return get_ui_manager().format_rich_panel(
        html.escape(info.get("title") or i18n.get(chat_id, "playlist_untitled")),
        [
            i18n.get(chat_id, "playlist_queued", count=queued_count),
            i18n.get(chat_id, "playlist_wait"),
        ],
        icon="🎶",
    )


def handle_group_download(url: str, chat_id: int, message_id: int, download_manager, message_thread_id: int | None = None):
    # Мгновенно отсекаем ссылки t.me (посты, каналы, файлы)
    if is_telegram_link(url):
        return

    try:
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "skip_download": True,
            "socket_timeout": 30,
            "retries": 2,
            "extractor_retries": 2,
            "nocheckcertificate": True,
            **config.cookie_ydl_opts(),
            **config.common_ydl_opts(),
            **config.geo_ydl_opts(),
        }

        info = run_ydl_with_geo_fallback(ydl_opts, lambda ydl: ydl.extract_info(url, download=False))

        if not info:
            logger.warning("Не удалось получить информацию для %s в группе %s", url, chat_id)
            return

        if info.get("_type") == "playlist":
            queue_playlist_downloads(
                download_manager=download_manager,
                chat_id=chat_id,
                message_id=message_id,
                reply_to_id=message_id,
                info=info,
                silent_mode=True,
                message_thread_id=message_thread_id,
            )
            return

        download_manager.add_task(
            url=url,
            chat_id=chat_id,
            message_id=message_id,
            info=info,
            action="best",
            reply_to_id=message_id,
            message_thread_id=message_thread_id,
            silent_mode=True,
        )
    except Exception as exc:
        # Группа может содержать произвольные ссылки. Неподдерживаемые или
        # защищенные страницы - ожидаемый ввод, а не ошибка приложения.
        logger.info("Ссылка из группы %s не поддерживается: %s", chat_id, exc)


def extract_video_info(
    bot,
    chat_id: int,
    user_message_id: int,
    url: str,
    status_message_id: int,
    cache: dict[int, dict],
    *,
    download_manager,
    build_download_markup,
    message_thread_id: int | None = None,
):
    ui_manager = get_ui_manager()

    # В личных сообщениях тоже блокируем Telegram-ссылки
    if is_telegram_link(url):
        try: bot.delete_message(chat_id, status_message_id)
        except Exception: pass
        return

    try:
        info, info_error = fetch_video_info_result(url)
        if not info:
            title, lines = describe_link_error(info_error, chat_id)
            _safe_edit_rich_message_text(
                bot,
                ui_manager.format_rich_panel(title, lines, icon="❌"),
                chat_id,
                status_message_id,
            )
            return

        if info.get("_type") == "playlist":
            queued_count = queue_playlist_downloads(
                download_manager=download_manager,
                chat_id=chat_id,
                message_id=status_message_id,
                reply_to_id=user_message_id,
                info=info,
                silent_mode=True,
                message_thread_id=message_thread_id,
            )

            if queued_count == 0:
                _safe_edit_rich_message_text(
                    bot,
                    f"<p>{i18n.get(chat_id, 'playlist_empty')}</p>",
                    chat_id,
                    status_message_id,
                )
                return

            _safe_edit_rich_message_text(
                bot,
                build_playlist_queued_text(chat_id, info, queued_count),
                chat_id,
                status_message_id,
            )
            return

        resolutions: dict[int, dict] = {}
        for item in info.get("formats", []):
            height = item.get("height")
            if height and item.get("vcodec", "none") != "none":
                existing = resolutions.get(height)
                if existing is None or (item.get("filesize") or 0) > (existing.get("filesize") or 0):
                    resolutions[height] = item

        cache[(chat_id, user_message_id)] = {
            "url": url,
            "info": info,
            "resolutions": resolutions,
            "thread_id": message_thread_id,
        }

        buttons_html = build_download_markup(user_message_id, info, resolutions)
        title = html.escape(info.get('title') or i18n.get(chat_id, 'untitled_video'))
        meta_parts = [part for part in (_format_duration(info.get('duration')), info.get('extractor_key')) if part]
        meta_line = html.escape(" · ".join(meta_parts)) if meta_parts else i18n.get(chat_id, "status_found_desc")
        description_html = ui_manager.format_description_block(chat_id, info.get('description'))
        _safe_edit_rich_message_text(
            bot,
            ui_manager.format_rich_panel(title, [meta_line]) + description_html + buttons_html,
            chat_id,
            status_message_id,
        )
    except Exception as exc:
        logger.exception("Ошибка extract_video_info: %s", exc)
        _safe_edit_rich_message_text(
            bot,
            f"<h3>❌ {i18n.get(chat_id, 'status_processing_err')}</h3>" + rich_paragraphs(describe_error(exc, chat_id)),
            chat_id,
            status_message_id,
        )
