"""First contact: a new user gets the interface in the language of their Telegram."""
from __future__ import annotations

import logging

from aiogram import Router
from aiogram.types import Message

from ..core.user_stats import get_stats_manager
from ..utils.i18n import i18n

logger = logging.getLogger(__name__)


def adopt_telegram_language(message: Message) -> None:
    """Remember the Telegram language of a private chat that has none yet.

    Whoever used the bot before without choosing a language keeps the default
    one: it must not change under them. /lang overrides this at any time.
    """
    if message.chat.type != "private" or not message.from_user or i18n.has_lang(message.chat.id):
        return

    # Telegram sends an IETF tag: "en", "en-US", "pt-br".
    lang = (message.from_user.language_code or "").lower().split("-")[0]
    if lang not in i18n.languages:
        return

    stats = get_stats_manager().get_user_stats(message.chat.id)
    if not stats.downloads_count and not stats.failed_downloads:
        i18n.set_lang(message.chat.id, lang)


def register_language_detection(router: Router) -> None:
    async def middleware(handler, message: Message, data: dict):
        try:
            adopt_telegram_language(message)
        except Exception:
            # Язык - не повод оставить человека без ответа.
            logger.exception("Не удалось определить язык чата %s", message.chat.id)
        return await handler(message, data)

    router.message.outer_middleware(middleware)
