import asyncio
import io
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aiogram import Bot, Dispatcher, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramNetworkError
from aiogram.fsm.storage.memory import MemoryStorage

import config
from src.core.download_manager import DownloadManager
from src.core.user_stats import get_stats_manager
from src.handlers.admin_handlers import register_admin_handlers
from src.handlers.command_handlers import register_command_handlers
from src.handlers.download_handlers import (
    register_download_handlers,
    set_download_manager,
)
from src.handlers.language import register_language_detection
from src.utils.admin_notifier import notify_admins_async
from src.utils.aiogram_bot_adapter import AiogramSyncBotAdapter
from src.utils.bot_commands import setup_bot_commands
from src.utils.ffmpeg_handler import has_ffmpeg
from src.utils.file_utils import cleanup_old_files, ensure_temp_dir
from src.utils.i18n import DEFAULT_LANG, Text, i18n
from src.utils.telegram_bot_wrapper import TelegramBotWrapper


class UnicodeStreamHandler(logging.StreamHandler):
    def __init__(self):
        super().__init__(sys.stdout)
        if sys.platform == "win32":
            self.stream = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


_file_handler = logging.FileHandler("bot.log", encoding="utf-8")
_stream_handler = UnicodeStreamHandler()
_log_level = getattr(logging, config.LOG_LEVEL, logging.INFO)

logging.basicConfig(
    level=_log_level,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[_file_handler, _stream_handler],
)
logging.getLogger("asyncio").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


def acquire_instance_lock(lock_path: str | os.PathLike | None = None):
    """Hold an advisory process lock for the lifetime of the returned file."""
    import fcntl

    path = Path(lock_path or (Path(__file__).resolve().parent / ".ytdlmsaver.lock"))
    lock_file = path.open("a+", encoding="ascii")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None

    lock_file.seek(0)
    lock_file.truncate()
    lock_file.write(str(os.getpid()))
    lock_file.flush()
    return lock_file


async def ensure_bot_api_available(bot: Bot, settings: config.Settings):
    try:
        await bot.get_me()
    except TelegramNetworkError as exc:
        if settings.bot_api_base_url:
            raise RuntimeError(
                f"The local Telegram Bot API at {settings.bot_api_base_url} is unavailable. "
                "Start telegram-bot-api, or remove BOT_API_BASE_URL from .env to use "
                "the cloud Bot API with its 50 MB limit."
            ) from exc
        raise


def check_instagram_cookies(cookies_file: str, max_age_days: int = 25) -> Text | None:
    """Предупреждение для админов, если Instagram-cookies отсутствуют или
    устарели; иначе None. YouTube тут ни при чём — он работает без cookies."""
    path = Path(cookies_file)
    if not path.is_file() or path.stat().st_size == 0:
        return Text("alert_cookies_missing")

    newest_expiry = 0
    has_instagram = False
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("#") or "instagram.com" not in line:
            continue
        parts = line.split("\t")
        if len(parts) != 7:
            continue
        has_instagram = True
        if parts[4].isdigit():
            newest_expiry = max(newest_expiry, int(parts[4]))

    if not has_instagram:
        return Text("alert_cookies_no_instagram")

    now = time.time()
    if newest_expiry and newest_expiry < now:
        return Text("alert_cookies_expired")
    file_age_days = (now - path.stat().st_mtime) / 86400
    if file_age_days > max_age_days:
        return Text("alert_cookies_stale", {"days": f"{file_age_days:.0f}"})
    return None


async def alert_admins(bot: Bot, alert: Text) -> None:
    logger.warning(i18n.translate(DEFAULT_LANG, alert.key, **alert.params))
    await notify_admins_async(bot, alert)


async def run():
    settings = config.validate_settings()

    ensure_temp_dir(settings.temp_dir)
    cleanup_old_files(settings.temp_dir)

    logger.info("Инициализация менеджера загрузок...")
    download_manager = DownloadManager(
        max_concurrent_downloads=settings.max_concurrent_downloads,
    )

    logger.info("Инициализация менеджера статистики...")
    get_stats_manager()

    logger.info("Инициализация aiogram...")
    session = None
    if settings.bot_api_base_url:
        api_server = TelegramAPIServer.from_base(
            settings.bot_api_base_url,
            is_local=settings.bot_api_is_local,
        )
        session = AiohttpSession(api=api_server, timeout=600)
        logger.info(
            "Используется Bot API server: %s (local=%s)",
            settings.bot_api_base_url,
            settings.bot_api_is_local,
        )

    bot = Bot(token=settings.bot_token, session=session)
    cloud_upload_bot = (
        Bot(token=settings.bot_token)
        if settings.bot_api_base_url and settings.bot_api_is_local
        else None
    )
    dispatcher = Dispatcher(storage=MemoryStorage())
    router = Router()

    try:
        await ensure_bot_api_available(bot, settings)

        sync_bot = TelegramBotWrapper(
            AiogramSyncBotAdapter(
                bot=bot,
                loop=asyncio.get_running_loop(),
                cloud_upload_bot=cloud_upload_bot,
            )
        )

        logger.info("Проверка FFmpeg...")
        if not has_ffmpeg():
            await alert_admins(bot, Text("alert_ffmpeg_missing"))

        cookies_alert = check_instagram_cookies(settings.cookies_file)
        if cookies_alert:
            await alert_admins(bot, cookies_alert)

        download_manager.set_bot(sync_bot)
        set_download_manager(download_manager)

        logger.info("Регистрация aiogram-хендлеров...")
        register_language_detection(router)
        register_download_handlers(router, sync_bot)
        register_command_handlers(router)
        register_admin_handlers(router)
        dispatcher.include_router(router)

        await setup_bot_commands(bot)

        logger.info("=" * 50)
        logger.info("YTDLMSaver запущен")
        logger.info("Групповой режим активирован")
        logger.info("=" * 50)

        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        if cloud_upload_bot:
            await cloud_upload_bot.session.close()
        await bot.session.close()


def main():
    instance_lock = acquire_instance_lock()
    if instance_lock is None:
        logger.warning("YTDLMSaver уже запущен; повторный экземпляр завершен")
        return

    try:
        asyncio.run(run())
    except RuntimeError as exc:
        logger.error("%s", exc)
        raise SystemExit(1)
    except (KeyboardInterrupt, SystemExit):
        logger.info("Завершение работы YTDLMSaver...")
    finally:
        instance_lock.close()


if __name__ == "__main__":
    main()
