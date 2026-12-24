from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import config

from ..utils.file_utils import sanitize_filename
from ..utils.message_templates import AUDIO_QUALITY, MessageTemplate, video_quality
from ..utils.retry_manager import UPLOAD_RETRY, NonRetryableError, retry_operation
from .download_support import record_download_success, show_status

logger = logging.getLogger(__name__)

_AUDIO_SUFFIXES = {".mp3", ".m4a", ".aac", ".ogg", ".wav", ".flac"}


@dataclass
class SentFile:
    """What Telegram returned for an upload; one instance per call, not shared."""

    file_id: str | None = None
    media_type: str | None = None
    width: int | None = None
    height: int | None = None
    duration: int | None = None
    caption_tail: str = ""


def _make_upload_progress_callback(task):
    # Вызывается из read() ProgressTrackingFSInputFile на event-loop треде
    # бота, а не в этом воркер-треде - как и task.progress при скачивании,
    # пишем в обычные атрибуты task без лока (тот же паттерн, что уже
    # используется для download-прогресса).
    state = {"last_sent": 0, "last_time": time.monotonic(), "started": False}

    def _on_progress(sent, total):
        if not state["started"]:
            state["started"] = True
            task.stage_started_at = time.time()
        task.stage = "upload"
        if total:
            task.progress = min(1.0, max(0.0, sent / total))

        now = time.monotonic()
        elapsed = now - state["last_time"]
        if elapsed >= 0.5:
            delta = sent - state["last_sent"]
            task.speed_bytes_per_sec = delta / elapsed if elapsed > 0 else 0.0
            state["last_sent"] = sent
            state["last_time"] = now

    return _on_progress


def _parse_ratio(value: str | None) -> float | None:
    if not value or value in {"0:1", "1:0", "0:0"}:
        return None

    try:
        numerator, denominator = value.split(":", 1)
        numerator_int = int(numerator)
        denominator_int = int(denominator)
    except (TypeError, ValueError):
        return None

    if numerator_int <= 0 or denominator_int <= 0:
        return None

    return numerator_int / denominator_int


def probe_video_metadata(file_path: str) -> dict:
    ffprobe_path = shutil.which("ffprobe")
    if not ffprobe_path:
        return {}

    command = [
        ffprobe_path,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,duration,sample_aspect_ratio:stream_tags=rotate:stream_side_data=rotation:format=duration",
        "-of",
        "json",
        file_path,
    ]

    try:
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        payload = json.loads(completed.stdout or "{}")
    except Exception as exc:
        logger.debug("Не удалось получить metadata видео через ffprobe: %s", exc)
        return {}

    streams = payload.get("streams") or []
    stream = streams[0] if streams else {}
    metadata: dict[str, int] = {}

    width = stream.get("width")
    height = stream.get("height")
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        sar = _parse_ratio(stream.get("sample_aspect_ratio"))
        if sar and sar != 1:
            width = max(1, round(width * sar))

        rotation = 0
        try:
            rotation = int((stream.get("tags") or {}).get("rotate") or 0)
        except (TypeError, ValueError):
            rotation = 0

        for side_data in stream.get("side_data_list") or []:
            try:
                rotation = int(side_data.get("rotation"))
                break
            except (TypeError, ValueError):
                continue

        if abs(rotation) % 180 == 90:
            width, height = height, width

        metadata["width"] = width
        metadata["height"] = height

    duration = stream.get("duration") or (payload.get("format") or {}).get("duration")
    try:
        duration_int = round(float(duration))
    except (TypeError, ValueError):
        duration_int = 0
    if duration_int > 0:
        metadata["duration"] = duration_int

    return metadata


def _video_metadata_from_info(info: dict) -> dict:
    metadata: dict[str, int] = {}

    width = info.get("width")
    height = info.get("height")
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        metadata["width"] = width
        metadata["height"] = height

    duration = info.get("duration")
    try:
        duration_int = round(float(duration))
    except (TypeError, ValueError):
        duration_int = 0
    if duration_int > 0:
        metadata["duration"] = duration_int

    return metadata


def _is_upload_transport_error(exc: Exception) -> bool:
    error_text = str(exc).lower()
    markers = (
        "clientdecodeerror",
        "failed to decode object",
        "connection reset",
        "server disconnected",
        "clientoserror",
        "request timeout",
        "timeout error",
    )
    return any(marker in error_text for marker in markers)


def _extract_file_id(response, media_type: str) -> str | None:
    return getattr(getattr(response, media_type, None), "file_id", None)


def send_file_with_retry(task, file_path: str, bot, thumbnail_path: str | None = None) -> SentFile:
    suffix = Path(file_path).suffix.lower()
    title = task.info.get("title") or task.info.get("id") or "video"
    file_size_bytes = os.path.getsize(file_path)
    file_size_mb = file_size_bytes / (1024 * 1024)
    metadata = probe_video_metadata(file_path) or _video_metadata_from_info(task.info)
    width, height = metadata.get("width"), metadata.get("height")
    duration = metadata.get("duration") or _video_metadata_from_info(task.info).get("duration")

    is_audio = task.action == "audio"
    # Полное описание уходит отдельным Rich-сообщением после файла (без лимита
    # в 1024 символа у caption, см. format_description_block).
    caption, caption_tail = MessageTemplate.split_caption(
        MessageTemplate.format_caption(
            title, quality=AUDIO_QUALITY if is_audio else video_quality(task.chat_id, width, height)
        )
    )
    sent = SentFile(caption_tail=caption_tail)
    common = {
        "reply_to_message_id": task.reply_to_id,
        "message_thread_id": task.message_thread_id,
    }
    length = {"duration": duration} if duration else {}

    def send_as_document():
        logger.debug("Sending as document: task_id=%s size=%.1fMB path=%s", task.task_id, file_size_mb, file_path)
        response = bot.send_document(
            task.chat_id,
            file_path,
            caption=caption,
            parse_mode="HTML",
            timeout=600,
            visible_file_name=f"{sanitize_filename(title) or 'video'}{suffix or '.mp4'}",
            on_progress=_make_upload_progress_callback(task),
            **common,
        )
        sent.file_id, sent.media_type = _extract_file_id(response, "document"), "document"

    def send_as_audio():
        response = bot.send_audio(
            task.chat_id,
            file_path,
            title=title,
            performer=task.info.get("uploader"),
            timeout=300,
            on_progress=_make_upload_progress_callback(task),
            **common,
            **length,
        )
        sent.file_id, sent.media_type = _extract_file_id(response, "audio"), "audio"

    def send_as_video():
        logger.debug(
            "Sending as video: task_id=%s size=%.1fMB path=%s metadata=%s thumbnail=%s",
            task.task_id, file_size_mb, file_path, metadata, thumbnail_path,
        )
        extras = dict(length)
        if width and height:
            extras.update(width=width, height=height)
        if thumbnail_path and os.path.exists(thumbnail_path):
            extras["thumbnail"] = thumbnail_path

        response = bot.send_video(
            task.chat_id,
            file_path,
            caption=caption,
            parse_mode="HTML",
            supports_streaming=True,
            timeout=600,
            on_progress=_make_upload_progress_callback(task),
            **common,
            **extras,
        )
        sent.file_id, sent.media_type = _extract_file_id(response, "video"), "video"
        sent.width, sent.height, sent.duration = width, height, duration

    def send_operation():
        if is_audio and suffix in _AUDIO_SUFFIXES:
            send = send_as_audio
        elif not is_audio and (config.BOT_API_IS_LOCAL or file_size_bytes <= config.SEND_AS_DOC_LIMIT):
            send = send_as_video
        else:
            send_as_document()
            return

        try:
            send()
        except Exception as exc:
            if not _is_upload_transport_error(exc):
                raise
            logger.warning("Upload failed, retrying as document: task_id=%s error=%s", task.task_id, exc)
            send_as_document()

    try:
        retry_operation(
            send_operation,
            UPLOAD_RETRY,
            operation_id=f"upload_{task.task_id}",
            on_retry=lambda attempt, delay: show_status(
                task, bot, "status_upload_retry", attempt=attempt, delay=f"{delay:.0f}"
            ),
        )
    except Exception as exc:
        logger.error("Ошибка при отправке файла после всех попыток: %s", exc)
        raise NonRetryableError(f"Upload failed after retries: {exc}") from exc

    record_download_success(task.chat_id, action="audio" if is_audio else "video", file_size_mb=file_size_mb)
    return sent
