"""Whole download tasks against a stub bot: what the user sees, in their language."""
import re
import threading

import pytest

from src.core import download_handler, file_cache, media_assets, photo_posts
from src.core.download_manager import render_progress
from src.core.models import DownloadTask
from src.utils.errors import DownloadCancelledError, UserFacingError
from src.utils.i18n import i18n
from src.utils.telegram_bot_wrapper import TelegramBotWrapper

EN, ES, RU = 2, 3, 1
CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)


class StubBot:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))

        return call

    def named(self, name):
        return [(args, kwargs) for called, args, kwargs in self.calls if called == name]

    @property
    def statuses(self):
        return [args[0] for args, _ in self.named("edit_rich_message_text")]


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(i18n, "user_langs", {"1": "ru", "2": "en", "3": "es"})
    outcomes = []
    monkeypatch.setattr(download_handler, "record_failed_download", lambda chat_id: outcomes.append("failed"))
    for module in (media_assets, photo_posts):
        monkeypatch.setattr(
            module, "record_download_success", lambda chat_id, action, file_size_mb: outcomes.append(action)
        )
    return outcomes


def _task(action, chat_id=EN, **overrides):
    values = {
        "url": "https://www.youtube.com/watch?v=x",
        "chat_id": chat_id,
        "message_id": 10,
        "action": action,
        "info": {"title": "My <clip>", "subtitles": {"en": []}, "thumbnail": "https://t/x.jpg"},
        "cancel_event": threading.Event(),
    }
    return DownloadTask(**{**values, **overrides})


def test_subtitles_are_sent_with_a_caption(monkeypatch, tmp_path, isolated):
    def fake_download(task, bot, work_dir):
        path = work_dir / "subtitle.en.srt"
        path.write_text("1", encoding="utf-8")
        return [path]

    monkeypatch.setattr(media_assets, "_download_subtitles", fake_download)
    bot = StubBot()
    download_handler.handle_download_task(_task("subtitles"), bot, tmp_path)

    (_args, kwargs), = bot.named("send_document")
    assert kwargs["caption"] == "📝 <b>Subtitles</b>\n🎬 My &lt;clip&gt;\n🗣️ Languages: en"
    assert isolated == ["subtitles"]
    assert bot.named("delete_message")
    assert list(tmp_path.iterdir()) == []


def test_subtitles_are_searched_in_the_language_of_the_chat():
    assert media_assets._subtitle_languages(ES) == ["es", "en", "ru"]
    assert media_assets._subtitle_languages(RU) == ["ru", "en"]


def test_thumbnail_is_sent_with_a_caption(monkeypatch, tmp_path, isolated):
    class Response:
        content = b"jpeg"
        headers = {"content-type": "image/jpeg"}

        def raise_for_status(self):
            pass

    monkeypatch.setattr(media_assets.requests, "get", lambda *args, **kwargs: Response())
    bot = StubBot()
    download_handler.handle_download_task(_task("thumbnail", chat_id=ES), bot, tmp_path)

    (_args, kwargs), = bot.named("send_document")
    assert kwargs["caption"] == "🖼️ <b>Miniatura del video</b>\n🎬 My &lt;clip&gt;"
    assert kwargs["visible_file_name"] == "My _clip__thumbnail.jpg"
    assert isolated == ["thumbnail"]


def test_gif_is_sent_with_a_caption(monkeypatch, tmp_path, isolated):
    def fake_video(task, bot, work_dir, variants):
        path = work_dir / "media.mp4"
        path.write_bytes(b"video")
        return path

    def fake_ffmpeg(args, timeout):
        with open(args[-1], "wb") as f:
            f.write(b"gif")

    monkeypatch.setattr(download_handler, "get_cached_file", lambda key: None)
    monkeypatch.setattr(download_handler, "has_ffmpeg", lambda: True)
    monkeypatch.setattr(download_handler, "download_first_available", fake_video)
    monkeypatch.setattr(media_assets, "run_ffmpeg", fake_ffmpeg)
    bot = StubBot()
    download_handler.handle_download_task(_task("gif"), bot, tmp_path)

    (_args, kwargs), = bot.named("send_animation")
    assert kwargs["caption"] == "✨ <b>My &lt;clip&gt;</b>"
    assert isolated == ["gif"]


def test_album_splits_by_ten_and_keeps_a_lone_video(tmp_path, isolated):
    files = []
    for index in range(11):
        path = tmp_path / f"{index:02d}.{'mp4' if index == 10 else 'jpg'}"
        path.write_bytes(b"x")
        files.append(path)
    bot = StubBot()
    photo_posts._send_album(_task("instagram_photo", reply_to_id=5), bot, files)

    (args, kwargs), = bot.named("send_media_group")
    assert len(args[1]) == 10 and kwargs["reply_to_message_id"] == 5
    assert args[1][0].caption and not args[1][1].caption
    (_args, kwargs), = bot.named("send_video")
    assert kwargs["caption"] is None and kwargs["reply_to_message_id"] is None
    assert isolated == ["instagram_photo"]


@pytest.mark.parametrize("chat_id", [EN, ES])
def test_failure_is_explained_in_the_language_of_the_chat(tmp_path, isolated, chat_id):
    bot = StubBot()
    task = _task("subtitles", chat_id=chat_id, info={"title": "x"})
    with pytest.raises(UserFacingError):
        download_handler.handle_download_task(task, bot, tmp_path)

    assert bot.statuses[-1] == f"<p>{i18n.get(chat_id, 'err_subs_none')}</p>"
    assert not any(CYRILLIC.search(status) for status in bot.statuses)
    assert isolated == ["failed"]


def test_group_failure_stays_silent(tmp_path):
    bot = StubBot()
    with pytest.raises(UserFacingError):
        download_handler.handle_download_task(_task("subtitles", info={}, silent_mode=True), bot, tmp_path)
    assert bot.calls == []


def test_cancelled_tiktok_download_does_not_fall_back_to_tikwm(monkeypatch, tmp_path, isolated):
    task = _task("best", url="https://www.tiktok.com/@x/video/1")

    def cancelled(*_args):
        task.cancel_event.set()
        raise DownloadCancelledError("stop")

    monkeypatch.setattr(download_handler, "get_cached_file", lambda key: None)
    monkeypatch.setattr(download_handler, "download_first_available", cancelled)
    monkeypatch.setattr(download_handler, "download_tiktok_video", lambda *args: pytest.fail("must not run"))
    bot = StubBot()
    download_handler.handle_download_task(task, bot, tmp_path)
    assert bot.calls == [] and isolated == []


@pytest.mark.parametrize("chat_id", [EN, ES])
@pytest.mark.parametrize("stage", ["download", "upload"])
def test_progress_is_translated(chat_id, stage):
    task = _task("best", chat_id=chat_id, info={}, progress=0.5, started_at=1.0, speed_bytes_per_sec=2048, stage=stage)
    text = render_progress(task)
    assert "50%" in text and "2.00 KB/s" in text and f"task_cancel_{task.task_id}" in text
    assert not CYRILLIC.search(text)


def test_wrapper_falls_back_to_plain_text():
    class Bot:
        sent = []

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

        def send_rich_message(self, *args, **kwargs):
            raise RuntimeError("Bad Request: can't parse rich message")

        def send_message(self, chat_id, text, **kwargs):
            self.sent.append(text)

        def send_video(self, chat_id, video, **kwargs):
            if "parse_mode" in kwargs:
                raise RuntimeError("Bad Request: can't parse entities")
            self.sent.append(kwargs["caption"])

    bot = TelegramBotWrapper(Bot())
    bot.send_rich_message(1, "<h3>Title</h3><p>a &amp; b</p>")
    bot.send_video(1, "file", caption="<b>x", parse_mode="HTML")
    assert Bot.sent == ["Title\na & b", "<b>x"]


@pytest.mark.parametrize("accepted", [True, False])
def test_known_file_is_resent_without_downloading(monkeypatch, tmp_path, accepted):
    monkeypatch.setattr(file_cache, "CACHE_FILE", str(tmp_path / "cache.json"))
    task = _task("best", chat_id=ES)
    file_cache.remember_file(
        file_cache.cache_key(task),
        {"file_id": "F1", "type": "video", "title": "Clip", "description": "Text", "width": 1080, "height": 1920},
    )

    class Bot(StubBot):
        def send_video(self, chat_id, video, **kwargs):
            if not accepted:
                raise RuntimeError("Bad Request: wrong file identifier")
            self.calls.append(("send_video", (chat_id, video), kwargs))

    def download(*_args):
        raise RuntimeError("downloading again")

    monkeypatch.setattr(download_handler, "download_first_available", download)
    bot = Bot()
    if not accepted:
        with pytest.raises(RuntimeError, match="downloading again"):
            download_handler.handle_download_task(task, bot, tmp_path)
        return

    download_handler.handle_download_task(task, bot, tmp_path)
    (args, kwargs), = bot.named("send_video")
    assert args == (ES, "F1")
    assert kwargs["caption"] == "🎬 <b>Clip</b>\n\n📊 1080p · con audio"
    assert "📝 Descripción" in bot.named("send_rich_message")[0][0][1]
