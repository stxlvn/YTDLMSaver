"""Every command and button through a real dispatcher, in every language."""
import asyncio
import datetime
import re

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.client.session.base import BaseSession
from aiogram.types import CallbackQuery, Chat, Message, Update, User

import config
from src.core import user_stats
from src.core.download_manager import DownloadManager
from src.handlers import download_handlers
from src.handlers.admin_handlers import register_admin_handlers
from src.handlers.command_handlers import register_command_handlers
from src.handlers.download_handlers import register_download_handlers
from src.utils.bot_commands import setup_bot_commands
from src.utils.i18n import i18n

USER = 7
CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
MESSAGE = Message(
    message_id=99, date=datetime.datetime.now(datetime.timezone.utc), chat=Chat(id=USER, type="private")
)


class RecordingSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.requests = []

    async def make_request(self, bot, method, timeout=None):
        self.requests.append(method)
        return MESSAGE.as_(bot) if type(method).__name__.startswith(("Send", "Edit")) else True

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        yield b""

    @property
    def texts(self) -> list[str]:
        found = []
        for method in self.requests:
            rich = getattr(method, "rich_message", None)
            found += [rich.html] if rich else []
            found += [text] if (text := getattr(method, "text", None)) else []
        return found


@pytest.fixture
def run(monkeypatch, tmp_path):
    stats = user_stats.UserStatsManager(str(tmp_path / "stats.db"), str(tmp_path / "none.json"))
    stats.record_download(USER, "video", 12.5)
    stats.record_download(USER, "audio", 3)
    stats.record_download(USER, "gif", 1)
    stats.record_failed_download(USER)
    manager = DownloadManager()  # без set_bot воркеры не запускаются
    monkeypatch.setattr(user_stats, "_stats_manager", stats)
    monkeypatch.setattr(config, "ADMIN_IDS", (USER,))
    monkeypatch.setattr(i18n, "_lang_file", str(tmp_path / "langs.json"))
    monkeypatch.setattr(download_handlers, "_download_manager", manager)

    session = RecordingSession()
    bot = Bot(token="42:TEST", session=session)
    router = Router()
    register_download_handlers(router, sync_bot=None)
    register_command_handlers(router)
    register_admin_handlers(router)
    dispatcher = Dispatcher()
    dispatcher.include_router(router)
    user = User(id=USER, is_bot=False, first_name="Test")

    def feed(lang: str, *events: str) -> RecordingSession:
        """Events: "/command" or text is a message, "=data" is a pressed button."""
        monkeypatch.setattr(i18n, "user_langs", {str(USER): lang})

        async def main():
            for index, event in enumerate(events, start=1):
                if event.startswith("="):
                    query = CallbackQuery(
                        id="1", from_user=user, chat_instance="1", message=MESSAGE, data=event[1:]
                    )
                    update = Update(update_id=index, callback_query=query)
                else:
                    message = MESSAGE.model_copy(update={"text": event, "from_user": user})
                    update = Update(update_id=index, message=message)
                await dispatcher.feed_update(bot, update)

        asyncio.run(main())
        return session

    feed.manager = manager
    feed.bot = bot
    yield feed
    stats.close()


SCENARIOS = {
    "menu": ("/start", "/help", "/status", "/cancel", "/stats"),
    "bad link": ("https://",),
    "expired buttons": ("=dl_best_5", "=cancel_5", "=cancel_all_downloads", "=task_cancel_x"),
    "admin": ("/admin", "/stats_global", "=admin_stats_global", "=admin_user_list", "=admin_back"),
    "clear": ("=admin_clear_db", "=admin_clear_confirm", "=admin_user_list", "=admin_stats_global", "/stats"),
    "broadcast": ("/broadcast", "hello", "=broadcast_confirm", "=broadcast_confirm"),
    "broadcast cancelled": ("=admin_broadcast", "=broadcast_cancel"),
}


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("lang", ["en", "es"])
def test_no_russian_or_raw_keys_outside_russian(run, lang, scenario):
    texts = run(lang, *SCENARIOS[scenario]).texts
    assert texts
    for text in texts:
        assert not CYRILLIC.search(text)
        assert not re.search(r"\{\w+\}|\b(?:admin|status|stats|err|menu|btn)_[a-z_]+\b", re.sub(r'data="[^"]*"', "", text))


def test_titles_do_not_repeat_their_icon(run):
    run.manager.add_task(url="u", chat_id=USER, message_id=1, info={}, action="best")
    for text in run("ru", "/stats", "/status", "/admin", "/stats_global").texts:
        title = re.search(r"<h3>(.*?)</h3>", text).group(1)
        assert title.split()[0] not in title.split()[1:]


def test_choosing_a_language_answers_in_it(run):
    session = run("ru", "/lang", "=setlang_es", "/help")
    offered, changed, help_text = session.texts
    assert all(name in offered for name in ("Русский", "English", "Español"))
    assert "español" in changed
    assert "Preguntas frecuentes" in help_text


def test_cancelling_active_downloads(run):
    for _ in range(2):
        run.manager.add_task(url="u", chat_id=USER, message_id=1, info={}, action="best")
    assert "Cancelled: 2" in run("en", "/cancel").texts[0]
    assert run.manager.active_tasks(USER) == []


def test_command_menu_is_set_for_every_language(run):
    asyncio.run(setup_bot_commands(run.bot))
    menus = {
        (type(method.scope).__name__, method.language_code): method.commands for method in run.bot.session.requests
    }
    for scope, count in (("NoneType", 6), ("BotCommandScopeChat", 9)):
        for lang in (None, "ru", "en", "es"):
            assert len(menus[scope, lang]) == count
    assert menus["NoneType", "en"][0].description == "Start the bot"
