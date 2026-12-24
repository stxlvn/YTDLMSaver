import logging

from aiogram import Bot
from aiogram.types import InputRichMessage

import config

from .i18n import Text
from .message_templates import rich_paragraphs

logger = logging.getLogger(__name__)


def notify_admins(bot, text: Text) -> None:
    """Alert from a worker thread, through the synchronous bot adapter."""
    for admin_id in config.ADMIN_IDS:
        try:
            bot.send_rich_message(admin_id, rich_paragraphs(text.render(admin_id)))
        except Exception as exc:
            logger.error("Не удалось уведомить администратора %s: %s", admin_id, exc)


async def notify_admins_async(bot: Bot, text: Text) -> None:
    for admin_id in config.ADMIN_IDS:
        rich = InputRichMessage(html=rich_paragraphs(text.render(admin_id)))
        try:
            await bot.send_rich_message(admin_id, rich)
        except Exception as exc:
            logger.error("Не удалось уведомить администратора %s: %s", admin_id, exc)
