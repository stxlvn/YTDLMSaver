import asyncio
import logging
import re
from urllib.parse import urlsplit, urlunsplit

from aiogram import Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ..core.formats import DEFAULT_ACTIONS, get_available_actions
from ..core.tiktok_photo_handler import is_tiktok_photo_url
from ..core.video_info import fetch_video_info
from ..utils.i18n import i18n
from ..utils.ui_manager import get_ui_manager
from .common import delete_or_replace, edit_rich, reply_rich
from .download_processing import extract_video_info as _extract_video_info, handle_group_download as _handle_group_download

logger = logging.getLogger(__name__)

HTTP_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
BARE_URL_RE = re.compile(
    r"(?:www\.)?(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}"
    r"(?:/[^\s<>\"'`]*)?",
    re.IGNORECASE,
)
SUPPORTED_SCHEMES = {"http", "https"}

_download_manager = None

def set_download_manager(manager):
    global _download_manager
    _download_manager = manager

def get_download_manager(): return _download_manager


def _topic_id(obj) -> int | None:
    """Forum-topic id of an incoming message / callback message, or None.

    Only real forum-topic messages carry `is_topic_message`; the General
    topic and plain groups don't, so replies there must stay unthreaded.
    """
    msg = getattr(obj, "message", obj)
    if getattr(msg, "is_topic_message", False):
        return getattr(msg, "message_thread_id", None)
    return None

def _fits_actions(height: int, actions: list[str]) -> bool:
    if height > 720:
        return "best" in actions
    return ("medium" if height > 480 else "low") in actions


def get_markup_builder(chat_id):
    # Кнопки встроены в тело Rich-сообщения через <tg-button-row>
    # (Bot API 10.3+), а не отдельной клавиатурой через reply_markup -
    # builder теперь возвращает готовый HTML-фрагмент, а не InlineKeyboardMarkup.
    ui_manager = get_ui_manager()

    def builder(message_id, info, resolutions):
        def button(key: str, action: str, style: str = "primary", **params) -> dict:
            return {
                "text": i18n.get(chat_id, key, **params),
                "callback_data": f"dl_{action}_{message_id}",
                "style": style,
            }

        url = info.get("webpage_url") or info.get("original_url")
        actions = list(DEFAULT_ACTIONS)
        if url:
            actions, full_info = get_available_actions(url)
            info = full_info or info

        heights = [
            item.get("height") or 0 for item in info.get("formats") or [] if item and item.get("vcodec") != "none"
        ]
        if max(heights, default=0) >= 2160 and "best" in actions:
            actions.remove("best")

        rows = []
        is_youtube = "youtube" in str(info.get("extractor_key") or "").lower() or "youtu" in str(url).lower()
        offered = [height for height in resolutions if _fits_actions(height, actions)]
        if is_youtube and offered:
            # Сначала привычные разрешения, затем нестандартные.
            common = [height for height in (4320, 2160, 1440, 1080, 720, 480, 360) if height in offered]
            other = sorted(set(offered) - set(common), reverse=True)
            buttons = [button("btn_res", f"res_{height}", height=height) for height in (common + other)[:6]]
            rows.extend(buttons[i:i + 2] for i in range(0, len(buttons), 2))
        else:
            if "best" in actions:
                rows.append([button("btn_max", "best")])
            rows.append([
                button("btn_res", action, height=height)
                for action, height in (("medium", 720), ("low", 480))
                if action in actions
            ])

        if "audio" in actions:
            rows.append([button("btn_audio", "audio")])
        if "gif" in actions and (info.get("duration") or 999) <= 30:
            rows.append([button("btn_gif", "gif")])
        if info.get("subtitles") or info.get("automatic_captions"):
            rows.append([button("btn_subs", "subtitles")])
        if info.get("thumbnail"):
            rows.append([button("btn_thumb", "thumbnail", style="success")])
        rows.append([
            {"text": i18n.get(chat_id, "btn_cancel"), "callback_data": f"cancel_{message_id}", "style": "danger"}
        ])
        return "".join(ui_manager.format_rich_button_row(row) for row in rows if row)

    return builder


# --- Извлечение и нормализация URL из сообщения (из origin/main) ---
# Умеет доставать голые ссылки без http://, чистит мусор по краям и
# нормализует mobile.twitter.com/m.x.com в twitter.com для консистентности.

def _extract_url_from_entities(text: str, entities) -> str | None:
    for entity in entities or []:
        entity_url = getattr(entity, "url", None)
        if entity_url:
            return entity_url

        if getattr(entity, "type", None) != "url":
            continue

        extract_from = getattr(entity, "extract_from", None)
        if callable(extract_from):
            return extract_from(text)

    return None


def _clean_download_target(value: str) -> str:
    target = value.strip().rstrip(".,;:!?)»”’]")

    if "://" not in target and "." in target.split("/", 1)[0]:
        target = f"https://{target}"

    try:
        parsed = urlsplit(target)
    except ValueError:
        return target

    host = (parsed.hostname or "").lower()
    twitter_hosts = {
        "x.com",
        "www.x.com",
        "mobile.x.com",
        "m.x.com",
        "twitter.com",
        "www.twitter.com",
        "mobile.twitter.com",
        "m.twitter.com",
    }
    if host in twitter_hosts:
        path_parts = [part for part in parsed.path.split("/") if part]
        if (
            len(path_parts) >= 3
            and path_parts[1] in {"status", "statuses"}
            and path_parts[2].isdigit()
        ):
            return urlunsplit(
                (
                    parsed.scheme,
                    "twitter.com",
                    f"/{path_parts[0]}/status/{path_parts[2]}",
                    "",
                    "",
                )
            )

    # axinstagram.com - сторонний "embed-fixer" зеркалящий Instagram по тем же
    # путям (/p/, /reel/, /reels/, ...) с добавленным собственным ?stkn=
    # токеном; ни yt-dlp, ни gallery-dl его не знают, поэтому переписываем на
    # настоящий instagram.com, где всё уже работает через cookies.txt.
    if host in {"axinstagram.com", "www.axinstagram.com"}:
        return urlunsplit((parsed.scheme, "www.instagram.com", parsed.path, "", ""))

    return target


def _is_probably_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False

    if parsed.scheme and parsed.scheme.lower() not in SUPPORTED_SCHEMES:
        return False

    host = parsed.hostname or ""
    if not parsed.scheme and not host:
        return False

    if host == "localhost":
        return True

    if "." not in host:
        return False

    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    if ascii_host != host.lower():
        return False

    labels = ascii_host.split(".")
    tld = labels[-1]
    if len(tld) < 2 or len(tld) > 24:
        return False

    return all(
        label
        and len(label) <= 63
        and re.fullmatch(r"[a-z0-9-]+", label, re.IGNORECASE)
        and not label.startswith("-")
        and not label.endswith("-")
        for label in labels
    )


def _extract_download_target(text: str, entities, caption_entities) -> str | None:
    entity_url = (
        _extract_url_from_entities(text, entities)
        or _extract_url_from_entities(text, caption_entities)
    )
    if entity_url:
        target = _clean_download_target(entity_url)
        return target if _is_probably_url(target) else None

    match = HTTP_URL_RE.search(text) or BARE_URL_RE.search(text)
    if match:
        target = _clean_download_target(match.group(0))
        return target if _is_probably_url(target) else None

    if (
        not any(char.isspace() for char in text)
        and ("://" in text or text.lower().startswith("www."))
    ):
        target = _clean_download_target(text)
        return target if _is_probably_url(target) else None

    return None


def _run_background_thread(func, *args, label: str, **kwargs):
    # asyncio.create_task без ссылки/done-callback молча теряет исключения
    # из фоновой задачи - здесь они хотя бы попадут в лог.
    task = asyncio.create_task(asyncio.to_thread(func, *args, **kwargs))

    def _consume_result(done_task: asyncio.Task):
        try:
            done_task.result()
        except asyncio.CancelledError:
            logger.debug("Фоновая задача отменена: %s", label)
        except Exception:
            logger.exception("Ошибка в фоновой задаче: %s", label)

    task.add_done_callback(_consume_result)
    return task


class _SelectionCache(dict):
    """video_info_cache: keyed by (chat_id, user_message_id).

    Entries are meant to be popped when the user picks a format, but Cancel
    and simply-ignored messages never reach that path, so without a cap this
    grows forever — one full yt-dlp info dict per unclicked link, for the
    life of the process. Evict oldest past _MAX so an abandoned bot still
    bounds its memory.
    """

    _MAX = 500

    def __setitem__(self, key, value):
        if len(self) >= self._MAX and key not in self:
            del self[next(iter(self))]
        super().__setitem__(key, value)


def register_download_handlers(router: Router, sync_bot):
    ui_manager = get_ui_manager()
    video_info_cache = _SelectionCache()

    async def _reply_panel(message: Message, title_key: str, description_key: str, icon: str) -> Message:
        chat_id = message.chat.id
        return await reply_rich(message, ui_manager.format_rich_panel(
            i18n.get(chat_id, title_key), [i18n.get(chat_id, description_key)], icon=icon
        ))

    async def process_url_message(message: Message, state: FSMContext):
        if message.from_user and message.from_user.is_bot: return
        # Не перехватываем ссылку, если пользователь сейчас в другом FSM-сценарии
        # (иначе тут раньше падал TypeError и бот молча переставал отвечать).
        if await state.get_state(): return
        text = (message.text or message.caption or "").strip()
        if not text or text.startswith("/"): return

        url = _extract_download_target(text, message.entities, message.caption_entities)
        chat_id = message.chat.id
        thread_id = _topic_id(message)
        if not url:
            if message.chat.type == "private":
                await _reply_panel(message, "err_url_title", "err_url_desc", "🔗")
            return

        is_ig = "instagram.com/p/" in url.lower()
        is_tt = is_tiktok_photo_url(url)

        if message.chat.type in {"group", "supergroup"} and not is_tt and not is_ig:
            logger.info("Получена ссылка в группе %s: %s", chat_id, url)
            _run_background_thread(_handle_group_download, url, chat_id, message.message_id, _download_manager, thread_id, label=f"group_download:{chat_id}:{message.message_id}")
            return

        if is_tt or is_ig:
            if is_tt: url = re.sub(r'/photo/', '/video/', url, flags=re.IGNORECASE)
            s_msg = await _reply_panel(message, "status_photo_title", "status_photo_desc", "🖼️")

            # Фоновый сбор оригинального текста для картинок перед стартом загрузки
            def _bg_photo_task():
                info = fetch_video_info(url) or {}
                _download_manager.add_task(
                    url=url,
                    chat_id=chat_id,
                    message_id=s_msg.message_id,
                    info={"title": info.get("title", ""), "description": info.get("description", ""), "duration": None},
                    action="tiktok_photo" if is_tt else "instagram_photo",
                    reply_to_id=message.message_id,
                    message_thread_id=thread_id,
                )

            _run_background_thread(_bg_photo_task, label=f"bg_photo:{chat_id}:{message.message_id}")
            return

        if any(x in url.lower() for x in ['tiktok.com', 'instagram.com/reel', 'youtube.com/shorts', 'youtu.be/shorts']):
            s_msg = await _reply_panel(message, "status_fast_title", "status_fast_desc", "⚡")
            _download_manager.add_task(url=url, chat_id=chat_id, message_id=s_msg.message_id, info={"title": "", "duration": None}, action="best", reply_to_id=message.message_id, message_thread_id=thread_id)
            return

        s_msg = await _reply_panel(message, "status_search_title", "status_search_desc", "🔍")
        _run_background_thread(_extract_video_info, sync_bot, chat_id, message.message_id, url, s_msg.message_id, video_info_cache, label=f"video_info:{chat_id}:{message.message_id}", download_manager=_download_manager, build_download_markup=get_markup_builder(chat_id), message_thread_id=thread_id)

    async def handle_download(call: CallbackQuery):
        parts = call.data.split("_")
        action, orig_id = parts[1], int(parts[-1])
        chat_id = call.message.chat.id
        dl_info = video_info_cache.pop((chat_id, orig_id), None)
        if dl_info is None: return await call.answer(i18n.get(chat_id, "err_expired"))
        await call.answer(i18n.get(chat_id, "status_add_queue_alert"))
        await edit_rich(call, ui_manager.format_rich_panel(
            i18n.get(chat_id, "status_add_queue_title"), [i18n.get(chat_id, "status_add_queue_desc")], icon="📥"
        ))
        _download_manager.add_task(url=dl_info["url"], chat_id=chat_id, message_id=call.message.message_id, info=dl_info["info"], action=action, format_param=int(parts[2]) if action == "res" else None, message_thread_id=dl_info.get("thread_id") or _topic_id(call.message))

    async def handle_cancel_all(call: CallbackQuery):
        chat_id = call.message.chat.id
        cancelled = _download_manager.cancel_all(chat_id)
        if not cancelled: return await call.answer(i18n.get(chat_id, "status_no_active"))
        summary = i18n.get(chat_id, "status_cancelled_count", count=cancelled)
        await call.answer(summary)
        await edit_rich(call, ui_manager.format_rich_panel(
            i18n.get(chat_id, "status_cancelled"), [summary, i18n.get(chat_id, "status_can_start_new")], icon="✅"
        ))

    async def handle_cancel(call: CallbackQuery):
        await call.answer()
        chat_id = call.message.chat.id
        video_info_cache.pop((chat_id, int(call.data.rsplit("_", 1)[-1])), None)
        await delete_or_replace(call, i18n.get(chat_id, "status_selection_cancelled"))

    async def handle_task_cancel(call: CallbackQuery):
        chat_id = call.message.chat.id
        cancelled = _download_manager.cancel_task(call.data.removeprefix("task_cancel_"))
        await call.answer(i18n.get(chat_id, "status_cancelled_count", count=int(cancelled)))
        await delete_or_replace(call, i18n.get(chat_id, "status_cancelled"))

    router.message.register(process_url_message, StateFilter(None), lambda m: bool((m.text or m.caption) and not (m.text or m.caption or "").strip().startswith("/")))
    router.callback_query.register(handle_download, lambda c: bool(c.data and c.data.startswith("dl_")))
    router.callback_query.register(handle_cancel_all, lambda c: c.data == "cancel_all_downloads")
    router.callback_query.register(handle_task_cancel, lambda c: bool(c.data and c.data.startswith("task_cancel_")))
    router.callback_query.register(handle_cancel, lambda c: bool(c.data and c.data.startswith("cancel_")))
