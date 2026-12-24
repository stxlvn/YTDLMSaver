from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from aiogram import Bot, Router
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import config

from ..core.user_stats import get_stats_manager
from ..utils.i18n import i18n
from ..utils.ui_manager import get_ui_manager
from .common import delete_or_replace, edit_rich, reply_rich

logger = logging.getLogger(__name__)

USER_LIST_LIMIT = 20


def is_admin(event: Message | CallbackQuery) -> bool:
    return bool(event.from_user and event.from_user.id in config.ADMIN_IDS)


class BroadcastStates(StatesGroup):
    waiting_for_message = State()


@dataclass
class BroadcastPayload:
    kind: str
    content: str  # текст сообщения или file_id
    caption: str | None = None
    entities: list | None = None


def _build_admin_buttons_html(chat_id: int) -> str:
    # Кнопки встроены в тело Rich-сообщения через <tg-button-row>
    # (Bot API 10.3+), а не отдельной клавиатурой через reply_markup -
    # см. core.telegram.org/bots/api#inputrichmessage, "Rich HTML style".
    ui_manager = get_ui_manager()
    return (
        ui_manager.format_rich_button_row([
            {"text": i18n.get(chat_id, "admin_btn_stats"), "callback_data": "admin_stats_global", "style": "primary"},
            {"text": i18n.get(chat_id, "admin_btn_bc"), "callback_data": "admin_broadcast", "style": "primary"},
        ])
        + ui_manager.format_rich_button_row([
            {"text": i18n.get(chat_id, "admin_btn_users"), "callback_data": "admin_user_list", "style": "primary"},
            {"text": i18n.get(chat_id, "admin_btn_clear"), "callback_data": "admin_clear_db", "style": "danger"},
        ])
    )


def _build_back_button_html(chat_id: int) -> str:
    ui_manager = get_ui_manager()
    return ui_manager.format_rich_button_row([
        {"text": i18n.get(chat_id, "admin_btn_back"), "callback_data": "admin_back"},
    ])


def _panel(chat_id: int, title_key: str, *lines: str, icon: str) -> str:
    return get_ui_manager().format_rich_panel(i18n.get(chat_id, title_key), list(lines), icon=icon)


def _build_broadcast_prompt(chat_id: int) -> str:
    buttons_html = get_ui_manager().format_rich_button_row([
        {"text": i18n.get(chat_id, "admin_btn_cancel"), "callback_data": "broadcast_cancel", "style": "danger"},
    ])
    return _panel(chat_id, "admin_bc_title", i18n.get(chat_id, "admin_bc_prompt"), icon="📣") + buttons_html


@dataclass(frozen=True)
class Totals:
    users: int
    active: int
    downloads: int
    videos: int
    audios: int
    other: int
    failed: int
    size_mb: float

    @classmethod
    def of(cls, all_stats: dict) -> Totals:
        items = all_stats.values()
        return cls(
            users=len(items),
            active=sum(1 for item in items if item.downloads_count > 0),
            downloads=sum(item.downloads_count for item in items),
            videos=sum(item.total_videos for item in items),
            audios=sum(item.total_audios for item in items),
            other=sum(item.total_other_downloads for item in items),
            failed=sum(item.failed_downloads for item in items),
            size_mb=sum(item.total_size_mb for item in items),
        )


def _build_stats_table(chat_id: int, rows: list[tuple[str, object]]) -> str:
    return get_ui_manager().format_rich_table([(i18n.get(chat_id, key), str(value)) for key, value in rows])


def _build_admin_panel_text(chat_id: int) -> str:
    totals = Totals.of(get_stats_manager().get_all_stats())
    table = _build_stats_table(chat_id, [
        ("admin_stat_active", totals.active),
        ("admin_stat_total", totals.downloads),
        ("stats_videos", totals.videos),
        ("stats_audio", totals.audios),
        ("stats_other", totals.other),
        ("stats_failed", totals.failed),
        ("admin_stat_size", f"{totals.size_mb:.1f} MB"),
    ])
    return (
        f"<h3>🛠️ {i18n.get(chat_id, 'admin_panel_title')}</h3>"
        f"{table}"
        f"<footer>{i18n.get(chat_id, 'admin_panel_footer')}</footer>"
        f"{_build_admin_buttons_html(chat_id)}"
    )


def _build_global_stats_rich(chat_id: int, *, show_back: bool = True) -> str:
    all_stats = get_stats_manager().get_all_stats()
    totals = Totals.of(all_stats)
    attempts = totals.downloads + totals.failed

    table = _build_stats_table(chat_id, [
        ("admin_stat_users", totals.users),
        ("admin_stat_active", totals.active),
        ("admin_stat_total", totals.downloads),
        ("stats_videos", totals.videos),
        ("stats_audio", totals.audios),
        ("stats_other", totals.other),
        ("stats_failed", totals.failed),
        ("stats_success", f"{totals.downloads / attempts * 100 if attempts else 0:.1f}%"),
        ("admin_stat_size", f"{totals.size_mb:.1f} MB"),
        ("admin_stat_avg_size", f"{totals.size_mb / totals.downloads if totals.downloads else 0:.2f} MB"),
        ("admin_stat_avg_dl", f"{totals.downloads / totals.users if totals.users else 0:.1f}"),
    ])

    # get_all_stats() уже отсортирован по числу загрузок.
    top_users = list(all_stats.items())[:5]
    if top_users:
        items = "".join(
            f"<li>{i18n.get(chat_id, 'admin_top_user', uid=uid, count=stats.downloads_count)}</li>"
            for uid, stats in top_users
        )
        top_block = f"<ol>{items}</ol>"
    else:
        top_block = f"<p>{i18n.get(chat_id, 'admin_no_users')}</p>"

    return (
        f"<h3>📊 {i18n.get(chat_id, 'admin_stats_title')}</h3>"
        f"{table}"
        f"<h3>{i18n.get(chat_id, 'admin_top_users')}</h3>"
        f"{top_block}"
        f"{_build_back_button_html(chat_id) if show_back else ''}"
    )


def _build_user_list_text(chat_id: int) -> str:
    ui_manager = get_ui_manager()
    users = list(get_stats_manager().get_all_stats().items())
    title = i18n.get(chat_id, "admin_users_title")

    if not users:
        panel = ui_manager.format_rich_panel(title, [i18n.get(chat_id, "admin_no_users")], icon="👥")
        return panel + _build_back_button_html(chat_id)

    columns = ("stats_dl_count", "stats_videos", "stats_audio", "stats_other", "stats_size")
    header = ("ID", " / ".join(i18n.get(chat_id, key) for key in columns))
    rows = [
        (
            str(uid),
            f"{stats.downloads_count} / {stats.total_videos} / {stats.total_audios} / {stats.total_other_downloads} / {stats.total_size_mb:.1f} MB",
        )
        for uid, stats in users[:USER_LIST_LIMIT]
    ]
    text = f"<h3>👥 {title}</h3>{ui_manager.format_rich_table(rows, header=header)}"
    if len(users) > USER_LIST_LIMIT:
        text += f"<p>{i18n.get(chat_id, 'admin_and_more', count=len(users) - USER_LIST_LIMIT)}</p>"
    return text + _build_back_button_html(chat_id)


def _extract_broadcast_payload(message: Message) -> BroadcastPayload | None:
    if message.text:
        return BroadcastPayload("text", message.text, entities=list(message.entities or []))

    media = {
        "photo": message.photo[-1] if message.photo else None,
        "video": message.video,
        "document": message.document,
        "audio": message.audio,
    }
    for kind, item in media.items():
        if item:
            return BroadcastPayload(kind, item.file_id, message.caption, list(message.caption_entities or []))
    return None


async def _send_broadcast_payload(bot: Bot, user_id: int, payload: BroadcastPayload):
    if payload.kind == "text":
        await bot.send_message(user_id, payload.content, entities=payload.entities)
        return

    send = {
        "photo": bot.send_photo,
        "video": bot.send_video,
        "document": bot.send_document,
        "audio": bot.send_audio,
    }[payload.kind]
    await send(user_id, payload.content, caption=payload.caption, caption_entities=payload.entities)


async def _broadcast(bot: Bot, user_ids: list[int], payload: BroadcastPayload, on_progress) -> tuple[int, int]:
    """Send the payload to everyone; returns how many were sent and failed."""
    sent = failed = 0
    for index, uid in enumerate(user_ids, start=1):
        try:
            try:
                await _send_broadcast_payload(bot, uid, payload)
            except TelegramRetryAfter as exc:
                # Telegram's own flood-control backoff, not a real failure -
                # wait it out and retry this user once before giving up.
                await asyncio.sleep(exc.retry_after)
                await _send_broadcast_payload(bot, uid, payload)
            sent += 1
            # ~20 msg/s держит нас ниже общего лимита Bot API (30/s) и не
            # долбит один и тот же чат чаще раза в секунду.
            await asyncio.sleep(0.05)
        except TelegramForbiddenError:
            failed += 1  # пользователь заблокировал бота - ожидаемо, не логируем
        except Exception as exc:
            failed += 1
            logger.warning("Рассылка: не удалось отправить %s: %s", uid, exc)
        if index % 10 == 0 or index == len(user_ids):
            await on_progress(sent, failed)
    return sent, failed


def register_admin_handlers(router: Router):
    ui_manager = get_ui_manager()
    broadcast_cache: dict[int, dict] = {}

    async def admin_command(message: Message, state: FSMContext):
        if not is_admin(message): return
        await state.clear()
        await reply_rich(message, _build_admin_panel_text(message.chat.id))

    async def broadcast_command(message: Message, state: FSMContext):
        if not is_admin(message): return
        await state.set_state(BroadcastStates.waiting_for_message)
        await state.update_data(from_panel=False)
        await reply_rich(message, _build_broadcast_prompt(message.chat.id))

    async def process_broadcast_message(message: Message, state: FSMContext):
        if not is_admin(message): return
        chat_id = message.chat.id
        from_panel = (await state.get_data()).get("from_panel", False)
        payload = _extract_broadcast_payload(message)
        if payload is None:
            return await reply_rich(
                message, _panel(chat_id, "admin_bc_err_title", i18n.get(chat_id, "admin_bc_err_desc"), icon="⚠️")
            )

        await state.clear()
        user_ids = list(get_stats_manager().get_all_stats())
        if not user_ids:
            return await reply_rich(
                message, _panel(chat_id, "admin_bc_no_users", i18n.get(chat_id, "admin_bc_no_users_desc"), icon="📣")
            )

        broadcast_cache[message.from_user.id] = {"payload": payload, "user_ids": user_ids, "from_panel": from_panel}
        buttons_html = ui_manager.format_rich_button_row([
            {"text": i18n.get(chat_id, "admin_btn_yes"), "callback_data": "broadcast_confirm", "style": "success"},
            {"text": i18n.get(chat_id, "admin_btn_cancel"), "callback_data": "broadcast_cancel", "style": "danger"},
        ])
        await reply_rich(message, _panel(
            chat_id,
            "admin_bc_confirm",
            i18n.get(chat_id, "admin_bc_receivers", count=len(user_ids)),
            i18n.get(chat_id, "admin_bc_continue"),
            icon="📣",
        ) + buttons_html)

    async def stats_global_command(message: Message):
        if not is_admin(message): return
        # Прямая команда - открыта не из /admin, возвращаться в панель некуда.
        await reply_rich(message, _build_global_stats_rich(message.chat.id, show_back=False))

    async def callback_admin_stats_global(call: CallbackQuery):
        if not is_admin(call) or not call.message: return
        await call.answer()
        await edit_rich(call, _build_global_stats_rich(call.message.chat.id))

    async def callback_admin_broadcast(call: CallbackQuery, state: FSMContext):
        if not is_admin(call) or not call.message: return
        await state.set_state(BroadcastStates.waiting_for_message)
        await state.update_data(from_panel=True)
        await call.answer()
        await edit_rich(call, _build_broadcast_prompt(call.message.chat.id))

    async def callback_admin_user_list(call: CallbackQuery):
        if not is_admin(call) or not call.message: return
        await call.answer()
        await edit_rich(call, _build_user_list_text(call.message.chat.id))

    async def callback_admin_clear_db(call: CallbackQuery):
        if not is_admin(call) or not call.message: return
        chat_id = call.message.chat.id
        await call.answer()
        buttons_html = ui_manager.format_rich_button_row([
            {"text": i18n.get(chat_id, "admin_btn_yes_clear"), "callback_data": "admin_clear_confirm", "style": "danger"},
            {"text": i18n.get(chat_id, "admin_btn_cancel"), "callback_data": "admin_back"},
        ])
        await edit_rich(call, _panel(
            chat_id,
            "admin_clear_title",
            i18n.get(chat_id, "admin_clear_q1"),
            i18n.get(chat_id, "admin_clear_q2"),
            icon="⚠️",
        ) + buttons_html)

    async def callback_admin_clear_confirm(call: CallbackQuery):
        if not is_admin(call) or not call.message: return
        chat_id = call.message.chat.id
        get_stats_manager().clear_all_stats()
        await call.answer(i18n.get(chat_id, "admin_clear_done"))
        await edit_rich(
            call,
            _panel(chat_id, "admin_clear_done", i18n.get(chat_id, "admin_clear_success"), icon="✅")
            + _build_back_button_html(chat_id),
        )

    async def callback_broadcast_confirm(call: CallbackQuery, bot: Bot):
        if not is_admin(call) or not call.message: return
        chat_id = call.message.chat.id
        data = broadcast_cache.pop(call.from_user.id, None)
        if not data: return await call.answer(i18n.get(chat_id, "admin_bc_not_found"), show_alert=True)
        await call.answer()
        user_ids = data["user_ids"]

        def report(title_key: str, sent: int, failed: int, icon: str) -> str:
            return _panel(
                chat_id,
                title_key,
                i18n.get(chat_id, "admin_bc_sent", sent=sent, total=len(user_ids)),
                i18n.get(chat_id, "admin_bc_failed", count=failed),
                icon=icon,
            )

        async def show_progress(sent: int, failed: int) -> None:
            try:
                await edit_rich(call, report("admin_bc_progress", sent, failed, "📣"))
            except Exception as exc:
                logger.debug("Рассылка: не удалось обновить прогресс: %s", exc)

        await edit_rich(call, report("admin_bc_started", 0, 0, "📣"))
        sent, failed = await _broadcast(bot, user_ids, data["payload"], show_progress)
        back_button = _build_back_button_html(chat_id) if data["from_panel"] else ""
        await edit_rich(call, report("admin_bc_finished", sent, failed, "✅") + back_button)

    async def callback_broadcast_cancel(call: CallbackQuery, state: FSMContext):
        if not is_admin(call) or not call.message: return
        await state.clear()
        broadcast_cache.pop(call.from_user.id, None)
        title = i18n.get(call.message.chat.id, "admin_bc_cancelled")
        await call.answer(title)
        # Отмена - тупиковое действие, не навигация: сообщение удаляется
        # вместо показа экрана "отменено" с кнопкой "Назад" в никуда.
        await delete_or_replace(call, title)

    async def callback_admin_back(call: CallbackQuery, state: FSMContext):
        if not is_admin(call) or not call.message: return
        await state.clear()
        await call.answer()
        await edit_rich(call, _build_admin_panel_text(call.message.chat.id))

    router.message.register(admin_command, Command("admin"))
    router.message.register(broadcast_command, Command("broadcast"))
    router.message.register(stats_global_command, Command("stats_global"))
    router.message.register(process_broadcast_message, BroadcastStates.waiting_for_message)
    router.callback_query.register(callback_admin_stats_global, lambda c: c.data == "admin_stats_global")
    router.callback_query.register(callback_admin_broadcast, lambda c: c.data == "admin_broadcast")
    router.callback_query.register(callback_admin_user_list, lambda c: c.data == "admin_user_list")
    router.callback_query.register(callback_admin_clear_db, lambda c: c.data == "admin_clear_db")
    router.callback_query.register(callback_admin_clear_confirm, lambda c: c.data == "admin_clear_confirm")
    router.callback_query.register(callback_broadcast_confirm, lambda c: c.data == "broadcast_confirm")
    router.callback_query.register(callback_broadcast_cancel, lambda c: c.data == "broadcast_cancel")
    router.callback_query.register(callback_admin_back, lambda c: c.data == "admin_back")
