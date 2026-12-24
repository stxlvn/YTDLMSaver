"""The "/" menu. Telegram shows it in the language of the user's app."""
from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.types import BotCommand, BotCommandScopeChat

import config

from .i18n import DEFAULT_LANG, i18n

logger = logging.getLogger(__name__)

USER_COMMANDS = ("start", "help", "lang", "status", "stats", "cancel")
ADMIN_COMMANDS = ("admin", "broadcast", "stats_global")


def build_commands(lang: str, *, admin: bool = False) -> list[BotCommand]:
    names = USER_COMMANDS + ADMIN_COMMANDS if admin else USER_COMMANDS
    return [BotCommand(command=name, description=i18n.translate(lang, f"cmd_{name}")) for name in names]


async def _set_commands(bot: Bot, *, admin: bool = False, scope=None) -> None:
    # Без language_code - меню для всех языков, которых нет в locales.json.
    await bot.set_my_commands(build_commands(DEFAULT_LANG, admin=admin), scope=scope)
    for lang in i18n.languages:
        await bot.set_my_commands(build_commands(lang, admin=admin), scope=scope, language_code=lang)


async def setup_bot_commands(bot: Bot) -> None:
    await _set_commands(bot)
    for admin_id in config.ADMIN_IDS:
        try:
            await _set_commands(bot, admin=True, scope=BotCommandScopeChat(chat_id=admin_id))
        except Exception as exc:
            logger.debug("Не удалось установить команды для админа %s: %s", admin_id, exc)
