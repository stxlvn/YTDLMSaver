"""Shortcuts shared by the aiogram handlers."""
from __future__ import annotations

import logging

from aiogram.types import CallbackQuery, InputRichMessage, Message, ReplyParameters

from ..utils.ui_manager import get_ui_manager

logger = logging.getLogger(__name__)


async def reply_rich(message: Message, html_content: str) -> Message:
    return await message.bot.send_rich_message(
        message.chat.id,
        InputRichMessage(html=html_content),
        reply_parameters=ReplyParameters(message_id=message.message_id),
    )


async def edit_rich(call: CallbackQuery, html_content: str) -> None:
    await call.message.edit_text(rich_message=InputRichMessage(html=html_content))


async def delete_or_replace(call: CallbackQuery, title: str) -> None:
    """Remove the message; if it is too old to delete, leave just a title."""
    try:
        await call.message.delete()
    except Exception:
        try:
            await edit_rich(call, get_ui_manager().format_rich_panel(title, icon="✕"))
        except Exception as exc:
            logger.debug("Не удалось убрать сообщение: %s", exc)
