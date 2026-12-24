import html
import logging
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from ..core.download_manager import format_time, progress_lines, seconds_left
from ..core.user_stats import get_stats_manager
from ..utils.i18n import i18n
from ..utils.ui_manager import get_ui_manager
from .common import edit_rich, reply_rich
from .download_handlers import get_download_manager

logger = logging.getLogger(__name__)


async def _reply(message: Message, html_content: str) -> None:
    try:
        await reply_rich(message, html_content)
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        logger.warning("Не удалось ответить на команду (rich) в чате %s: %s", message.chat.id, exc)


def _task_lines(task, chat_id) -> list[str]:
    title = html.escape(task.info.get("title") or i18n.get(chat_id, "untitled_video"))
    if task.status != "downloading":
        return [f"⏳ <b>{title}</b>", i18n.get(chat_id, "status_queue")]

    remaining = seconds_left(task)
    if remaining is None:
        state = i18n.get(chat_id, "status_calc")
    elif remaining > 0:
        state = i18n.get(chat_id, "status_time_left", time=format_time(remaining, chat_id))
    else:
        state = i18n.get(chat_id, "status_finishing")
    icon = "⬆️" if task.stage == "upload" else "⬇️"
    return [f"{icon} <b>{title}</b>", *progress_lines(task), state]


def _stats_rows(stats, chat_id) -> list[tuple[str, str]]:
    def row(key: str, value) -> tuple[str, str]:
        return i18n.get(chat_id, key), str(value)

    def date(value: str) -> str:
        return datetime.fromisoformat(value).strftime(i18n.get(chat_id, "_datetime_format"))

    rows = [
        row("stats_dl_count", stats.downloads_count),
        row("stats_videos", stats.total_videos),
        row("stats_size", f"{stats.total_size_mb:.1f} MB"),
    ]
    if stats.total_audios:
        rows.append(row("stats_audio", stats.total_audios))
    if stats.total_other_downloads:
        rows.append(row("stats_other", stats.total_other_downloads))
    if stats.failed_downloads:
        rows.append(row("stats_failed", stats.failed_downloads))
    if stats.first_download_date:
        rows.append(row("stats_first", date(stats.first_download_date)))
    if stats.last_download_date:
        rows.append(row("stats_last", date(stats.last_download_date)))
    attempts = stats.downloads_count + stats.failed_downloads
    rows.append(row("stats_success", f"{stats.downloads_count / attempts * 100:.1f}%"))
    return rows


def register_command_handlers(router: Router):
    ui_manager = get_ui_manager()

    async def send_welcome(message: Message, state: FSMContext):
        await state.clear()
        chat_id = message.chat.id
        await _reply(message, ui_manager.format_rich_panel(
            "YTDLMSaver",
            i18n.get(chat_id, "menu_welcome").split("\n"),
            footer=i18n.get(chat_id, "menu_footer"),
        ))

    async def help_command(message: Message, state: FSMContext):
        await state.clear()
        chat_id = message.chat.id
        await _reply(message, ui_manager.format_rich_panel(
            i18n.get(chat_id, "menu_faq"), i18n.get(chat_id, "menu_help").split("\n"), icon="📖"
        ))

    async def lang_command(message: Message, state: FSMContext):
        await state.clear()
        buttons_html = "".join(
            ui_manager.format_rich_button_row([
                {"text": i18n.translate(lang, "_lang_name"), "callback_data": f"setlang_{lang}"}
            ])
            for lang in i18n.languages
        )
        await _reply(message, f"<p>{i18n.get(message.chat.id, 'menu_lang')}</p>{buttons_html}")

    async def lang_callback(call: CallbackQuery):
        chat_id = call.message.chat.id
        # Только этот чат: выбор в группе не должен менять личный чат нажавшего.
        i18n.set_lang(chat_id, call.data.removeprefix("setlang_"))
        await edit_rich(call, f"<p>{i18n.get(chat_id, 'lang_changed')}</p>")
        await call.answer()

    async def status_command(message: Message, state: FSMContext):
        await state.clear()
        chat_id = message.chat.id
        manager = get_download_manager()
        if not manager:
            return await _reply(message, f"<p>{i18n.get(chat_id, 'status_manager_starting')}</p>")

        tasks = manager.active_tasks(chat_id)
        if not tasks:
            return await _reply(message, ui_manager.format_rich_panel(
                i18n.get(chat_id, "status_no_downloads"), [i18n.get(chat_id, "status_no_downloads_desc")], icon="✅"
            ))

        lines = [line for task in tasks for line in _task_lines(task, chat_id)]
        buttons_html = ui_manager.format_rich_button_row([
            {"text": i18n.get(chat_id, "btn_cancel_all"), "callback_data": "cancel_all_downloads", "style": "danger"},
        ])
        await _reply(
            message, ui_manager.format_rich_panel(i18n.get(chat_id, "status_your_dl"), lines, icon="📦") + buttons_html
        )

    async def cancel_download(message: Message, state: FSMContext):
        await state.clear()
        chat_id = message.chat.id
        manager = get_download_manager()
        if not manager:
            return await _reply(message, f"<p>{i18n.get(chat_id, 'status_manager_starting')}</p>")

        cancelled = manager.cancel_all(chat_id)
        if not cancelled:
            return await _reply(message, ui_manager.format_rich_panel(
                i18n.get(chat_id, "status_nothing_to_cancel"), [i18n.get(chat_id, "status_no_active")], icon="⏳"
            ))
        await _reply(message, ui_manager.format_rich_panel(
            i18n.get(chat_id, "status_cancelled"),
            [i18n.get(chat_id, "status_cancelled_count", count=cancelled), i18n.get(chat_id, "status_can_start_new")],
            icon="✅",
        ))

    async def stats_command(message: Message, state: FSMContext):
        await state.clear()
        chat_id = message.chat.id
        stats = get_stats_manager().get_user_stats(chat_id)
        title = i18n.get(chat_id, "menu_stats")
        if stats.downloads_count == 0:
            return await _reply(
                message, ui_manager.format_rich_panel(title, [i18n.get(chat_id, "stats_no_dl")], icon="📊")
            )
        await _reply(message, f"<h3>📊 {title}</h3>{ui_manager.format_rich_table(_stats_rows(stats, chat_id))}")

    router.message.register(send_welcome, CommandStart())
    router.message.register(help_command, Command("help"))
    router.message.register(lang_command, Command("lang"))
    router.message.register(status_command, Command("status"))
    router.message.register(cancel_download, Command("cancel"))
    router.message.register(stats_command, Command("stats"))
    router.callback_query.register(lang_callback, F.data.startswith("setlang_"))
