"""GIF, subtitles and thumbnail: everything that is not the video file itself."""
from __future__ import annotations

import logging
import subprocess
import time
from pathlib import Path

import requests
import yt_dlp

import config

from ..utils.errors import UserFacingError
from ..utils.ffmpeg_handler import ffmpeg_ydl_opts, run_ffmpeg
from ..utils.file_utils import sanitize_filename
from ..utils.i18n import i18n
from ..utils.message_templates import MessageTemplate
from ..utils.retry_manager import SUBTITLE_RETRY, retry_operation
from .access import ensure_file_fits
from .download_support import (
    delete_status,
    describe_work_dir,
    ensure_task_work_dir,
    format_file_size,
    record_download_success,
    show_status,
)

logger = logging.getLogger(__name__)

_GIF_FILTER = "fps=15,scale=480:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
_GIF_TIMEOUT = 120
# Помимо языка чата субтитры всегда ищем на этих языках.
_COMMON_SUBTITLE_LANGS = ("en", "ru")
_RATE_LIMIT_PAUSE = 10


def _size_mb(path: Path) -> float:
    return path.stat().st_size / (1024 * 1024)


def _send_options(task) -> dict:
    return {
        "reply_to_message_id": task.reply_to_id,
        "message_thread_id": task.message_thread_id,
        "parse_mode": "HTML",
    }


def convert_to_gif_and_send(task, video_path, bot) -> None:
    show_status(task, bot, "status_gif")
    gif_path = Path(video_path).with_suffix(".gif")
    try:
        try:
            run_ffmpeg(["-i", str(video_path), "-vf", _GIF_FILTER, "-y", str(gif_path)], timeout=_GIF_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            raise UserFacingError("err_gif_timeout", detail="GIF conversion timed out") from exc
        except RuntimeError as exc:
            raise UserFacingError("err_gif", detail=f"GIF conversion failed: {exc}") from exc

        bot.send_animation(
            task.chat_id,
            str(gif_path),
            caption=MessageTemplate.format_gif_caption(task.info.get("title")),
            timeout=600,
            **_send_options(task),
        )
        record_download_success(task.chat_id, action="gif", file_size_mb=_size_mb(gif_path))
    finally:
        gif_path.unlink(missing_ok=True)
    delete_status(task, bot)


def _subtitle_languages(chat_id) -> list[str]:
    return list(dict.fromkeys((i18n.get_lang(chat_id), *_COMMON_SUBTITLE_LANGS)))


def _download_subtitles(task, bot, work_dir: Path) -> list[Path]:
    """Fetch every language at once; if that fails, one language at a time."""
    ydl_params = {
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitlesformat": "srt/best",
        "postprocessors": [{"key": "FFmpegSubtitlesConvertor", "format": "srt", "when": "before_dl"}],
        "skip_download": True,
        "outtmpl": str(work_dir / "subtitle.%(ext)s"),
        "quiet": True,
        "noprogress": True,
        "no_warnings": True,
        "socket_timeout": 30,
        **config.cookie_ydl_opts(),
        **config.common_ydl_opts(),
        **ffmpeg_ydl_opts(),
    }
    languages = _subtitle_languages(task.chat_id)

    for attempt, langs in enumerate([languages, *([lang] for lang in languages)], start=1):
        def download():
            with yt_dlp.YoutubeDL({**ydl_params, "subtitleslangs": langs}) as ydl:
                ydl.download([task.url])

        show_status(task, bot, "status_subs_dl", langs=", ".join(langs))
        try:
            retry_operation(
                download,
                SUBTITLE_RETRY,
                operation_id=f"subtitles_{task.task_id}_{attempt}",
                on_retry=lambda retry, _delay: show_status(task, bot, "status_subs_retry", attempt=retry),
            )
            break
        except Exception as exc:
            logger.warning("Ошибка при попытке скачать субтитры (langs=%s): %s", langs, exc)
            if "429" not in str(exc) and "too many requests" not in str(exc).lower():
                break
            # yt-dlp пишет языки по очереди: до отказа часть могла скачаться.
            if any(work_dir.glob("*.srt")):
                break
            show_status(task, bot, "status_subs_wait")
            time.sleep(_RATE_LIMIT_PAUSE)

    return sorted(work_dir.glob("*.srt"))


def download_and_send_subtitles(task, bot, temp_dir) -> None:
    show_status(task, bot, "status_subs_search")
    if not task.info.get("subtitles") and not task.info.get("automatic_captions"):
        raise UserFacingError("err_subs_none", detail=f"{task.url} has no subtitles")

    work_dir = ensure_task_work_dir(task, temp_dir)
    subtitle_files = _download_subtitles(task, bot, work_dir)
    if not subtitle_files:
        raise UserFacingError(
            "err_subs",
            detail=f"no subtitle files after download, work_dir: {describe_work_dir(work_dir)}",
        )

    total_size_mb = sum(_size_mb(path) for path in subtitle_files)
    for index, srt_path in enumerate(subtitle_files):
        if index > 0:
            time.sleep(1)
        # subtitle.en.srt -> en
        lang = srt_path.suffixes[-2].lstrip(".") if len(srt_path.suffixes) > 1 else ""
        bot.send_document(
            task.chat_id,
            str(srt_path),
            caption=MessageTemplate.format_subtitles_caption(
                task.chat_id, task.info.get("title"), [lang] if lang else []
            ),
            **_send_options(task),
        )

    record_download_success(task.chat_id, action="subtitles", file_size_mb=total_size_mb)
    delete_status(task, bot)


def _best_thumbnail_url(task) -> str:
    thumbnail_url = task.info.get("thumbnail")
    if not thumbnail_url:
        raise UserFacingError("err_thumb_none", detail=f"{task.url} has no thumbnail")

    video_id = task.info.get("id")
    if video_id and ("youtube.com" in task.url or "youtu.be" in task.url):
        for name in ("maxresdefault", "sddefault", "hqdefault"):
            candidate = f"https://img.youtube.com/vi/{video_id}/{name}.jpg"
            try:
                if requests.head(candidate, timeout=5).status_code == 200:
                    return candidate
            except requests.RequestException:
                continue
    return thumbnail_url


def download_and_send_thumbnail(task, bot, temp_dir) -> None:
    work_dir = ensure_task_work_dir(task, temp_dir)
    thumbnail_url = _best_thumbnail_url(task)
    show_status(task, bot, "status_thumb_dl")

    try:
        response = requests.get(
            thumbnail_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            timeout=30,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise UserFacingError("err_thumb", detail=str(exc)) from exc

    title = task.info.get("title")
    extension = "png" if "png" in response.headers.get("content-type", "").lower() else "jpg"
    # Имя файла ограничено 255 байтами, а кириллица занимает по два.
    file_name = f"{sanitize_filename(title or 'video')[:100]}_thumbnail.{extension}"
    file_path = work_dir / file_name
    file_path.write_bytes(response.content)
    ensure_file_fits(len(response.content))

    show_status(task, bot, "status_thumb_send", size=format_file_size(len(response.content)))
    bot.send_document(
        task.chat_id,
        str(file_path),
        caption=MessageTemplate.format_thumbnail_caption(task.chat_id, title),
        visible_file_name=file_name,
        timeout=120,
        **_send_options(task),
    )
    record_download_success(task.chat_id, action="thumbnail", file_size_mb=_size_mb(file_path))
    delete_status(task, bot)
