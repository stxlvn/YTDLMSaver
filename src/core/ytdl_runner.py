"""Runs yt-dlp for one task: timeouts, cancellation, progress, fallback qualities."""
from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

import config

from ..utils.errors import DownloadCancelledError
from ..utils.ffmpeg_handler import ffmpeg_ydl_opts
from .download_support import describe_work_dir, find_completed_files, show_status
from .formats import DownloadVariant
from .video_info import run_ydl_with_geo_fallback

logger = logging.getLogger(__name__)


def _download_with_timeout(url: str, ydl_params: dict, timeout_seconds: int, task):
    # Раньше yt-dlp скачивался в отдельном форкнутом процессе с IPC-очередью,
    # чтобы зависшая сеть не вешала воркер навсегда. На shared-хостинге с
    # ограниченной памятью форк дублирует адресное пространство процесса и
    # сам по себе мог провоцировать OOM/SIGKILL. Таймаут, отмена и stall-
    # таймаут теперь проверяются прямо в progress_hook (yt-dlp вызывает его
    # без try/except - см. downloader/common.py:_hook_progress - так что
    # исключение из хука долетает наружу через ydl.download()).
    task.progress = 0.0
    task.speed_bytes_per_sec = 0.0
    task.stage = "download"
    task.stage_started_at = time.time()

    started_at = time.monotonic()
    deadline = started_at + timeout_seconds
    last_activity = started_at

    # bestvideo+bestaudio скачивается как ДВА отдельных файла в рамках одного
    # ydl.download(): видео-поток 0->100%, затем аудио-поток заново с 0->100%.
    # Суммируем downloaded/total по всем виденным файлам, чтобы бар был
    # монотонным и отражал прогресс по всей задаче целиком.
    file_totals: dict[str, int] = {}
    file_downloaded: dict[str, int] = {}
    # Пока не увидим hook для второго (аудио) файла, его размер неизвестен,
    # так что после завершения видео комбинированный total временно равен
    # только размеру видео - и ratio на миг показывает 100%. Как только аудио
    # начинает скачиваться, total увеличивается, и ratio просел бы обратно
    # (например 100% -> 92%). max_ratio_seen не даёт прогрессу идти назад.
    max_ratio_seen = 0.0

    def _emit_combined(speed):
        nonlocal max_ratio_seen
        overall_total = sum(file_totals.values())
        if not overall_total:
            return
        overall_downloaded = sum(file_downloaded.values())
        ratio = overall_downloaded / overall_total
        if ratio < max_ratio_seen:
            overall_downloaded = max_ratio_seen * overall_total
        else:
            max_ratio_seen = ratio
        task.progress = min(1.0, max(0.0, overall_downloaded / overall_total))
        task.speed_bytes_per_sec = speed or 0

    def progress_hook(data):
        nonlocal last_activity
        now = time.monotonic()

        if task.cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled by the user")
        if now >= deadline:
            raise TimeoutError(f"Download timed out after {timeout_seconds} seconds")

        status = data.get("status")
        filename = data.get("filename") or data.get("tmpfilename") or "unknown"
        if status == "downloading":
            downloaded = data.get("downloaded_bytes", 0)
            # Активность по downloaded_bytes отслеживаем независимо от того,
            # известен ли total - иначе поток без Content-Length (например
            # некоторые live/fragment-форматы) ловил бы stall-таймаут, даже
            # активно скачиваясь, просто потому что total никогда не появляется.
            if file_downloaded.get(filename) != downloaded:
                last_activity = now
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            speed = data.get("speed") or 0
            if total:
                file_totals[filename] = total
                file_downloaded[filename] = downloaded
                _emit_combined(speed)
            else:
                file_downloaded[filename] = downloaded
        elif status == "finished":
            total = data.get("total_bytes") or file_totals.get(filename)
            if total:
                file_totals[filename] = total
                file_downloaded[filename] = total
                _emit_combined(0)
            last_activity = now

        if now - last_activity >= config.DOWNLOAD_STALL_TIMEOUT_SECONDS:
            raise TimeoutError(
                "Download made no progress for "
                f"{config.DOWNLOAD_STALL_TIMEOUT_SECONDS} seconds"
            )

    params = dict(ydl_params)
    params["progress_hooks"] = [progress_hook]

    run_ydl_with_geo_fallback(params, lambda ydl: ydl.download([url]))

    task.progress = 1.0


def _base_ydl_params(variant: DownloadVariant) -> dict:
    ydl_params = {
        "format": variant.format,
        "outtmpl": variant.output_template,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "merge_output_format": "mp4",
        "http_chunk_size": 5 * 1024 * 1024,
        "buffersize": 64 * 1024,
        "noresizebuffer": True,
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
        "extractor_retries": 3,
        "file_access_retries": 3,
        "concurrent_fragment_downloads": 1,
        "max_filesize": config.MAX_FILE_SIZE,
        "continuedl": True,
        "overwrites": True,
        "trim_file_name": 180,
        "nocheckcertificate": True,
        # No custom User-Agent: PO-token-protected CDN URLs (age-restricted /
        # some other videos) are bound to the UA yt-dlp used to extract the
        # format, and this override didn't match it — CDN download got a
        # blanket HTTP 403 for that content. yt-dlp's own per-client UA is
        # what the signed URL expects; only override headers that can't
        # cause that kind of mismatch.
        "http_headers": {"Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8"},
        **config.cookie_ydl_opts(),
        **config.common_ydl_opts(),
        **config.geo_ydl_opts(),
        **ffmpeg_ydl_opts(),
    }

    if variant.postprocessors:
        ydl_params["postprocessors"] = list(variant.postprocessors)

    if config.DOWNLOAD_RATE_LIMIT_BYTES > 0:
        ydl_params["ratelimit"] = config.DOWNLOAD_RATE_LIMIT_BYTES

    return ydl_params


def _clear_work_dir(work_dir: Path) -> None:
    for path in work_dir.iterdir():
        try:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except Exception as exc:
            logger.debug("Не удалось очистить временный файл %s: %s", path, exc)


def _can_try_next_variant(exc: Exception) -> bool:
    error_text = str(exc).lower()
    permanent_markers = (
        "private",
        "unsupported url",
        "not a valid url",
        "copyright",
        "sign in to confirm",
        "login required",
        "video unavailable",
        "this video is unavailable",
        "403",
        "404",
    )
    return not any(marker in error_text for marker in permanent_markers)


def _describe_failure(errors: list[str]) -> str:
    """Technical summary; errors.classify_error() turns it into a user message."""
    lowered = [error.lower() for error in errors]
    if any("killed by server" in error or "exit code -9" in error for error in lowered):
        return f"Download failed, a process was killed by server. Last error: {errors[-1]}"
    return f"Download failed. Last error: {errors[-1]}"


def download_first_available(task, bot, work_dir: Path, variants: list[DownloadVariant]) -> Path:
    """Try the variants in order and return the first file that downloads."""
    errors: list[str] = []

    for index, variant in enumerate(variants, start=1):
        if task.cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled by the user")

        _clear_work_dir(work_dir)
        if index == 1:
            show_status(task, bot, "status_dl")
        else:
            show_status(task, bot, "status_dl_fallback", quality=variant.label)

        logger.info(
            "Download format selected: task_id=%s action=%s format_param=%s variant=%s format=%s",
            task.task_id,
            task.action,
            task.format_param,
            variant.label,
            variant.format,
        )

        try:
            _download_with_timeout(
                task.url,
                _base_ydl_params(variant),
                config.DOWNLOAD_TIMEOUT_SECONDS,
                task,
            )
        except DownloadCancelledError:
            raise
        except Exception as exc:
            errors.append(f"{variant.label}: {exc}")
            logger.warning(
                "Download variant failed: task_id=%s variant=%s error=%s",
                task.task_id,
                variant.label,
                exc,
            )
            if index == len(variants) or not _can_try_next_variant(exc):
                raise RuntimeError(_describe_failure(errors)) from exc
            continue

        downloaded_files = find_completed_files(work_dir)
        if downloaded_files:
            return max(downloaded_files, key=lambda path: path.stat().st_mtime)

        contents = describe_work_dir(work_dir)
        errors.append(f"{variant.label}: file not found after download ({contents})")
        logger.error(
            "Файл не найден после скачивания. task_id=%s, action=%s, work_dir=%s, contents=%s",
            task.task_id,
            task.action,
            work_dir,
            contents,
        )

    raise FileNotFoundError(_describe_failure(errors))
