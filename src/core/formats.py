"""Which formats to offer for a link and which to try when downloading it."""
from __future__ import annotations

import logging
from dataclasses import dataclass

import config

from .video_info import run_ydl_with_geo_fallback

logger = logging.getLogger(__name__)

DEFAULT_ACTIONS = ("best", "medium", "low", "audio", "gif")
_MAX_OFFERED_SIZE = 2 * 1024 * 1024 * 1024


def _format_size(item: dict) -> int | None:
    return item.get("filesize") or item.get("filesize_approx") or item.get("clen")


def get_available_actions(url: str) -> tuple[list[str], dict | None]:
    """Actions whose files fit the upload limit, and the full info of the link."""
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        **config.cookie_ydl_opts(),
        **config.common_ydl_opts(),
        **config.geo_ydl_opts(),
    }
    try:
        info = run_ydl_with_geo_fallback(ydl_opts, lambda ydl: ydl.extract_info(url, download=False))
        formats = info.get("formats") or []
        if not formats:
            return list(DEFAULT_ACTIONS), info

        max_audio_size = max(
            (
                _format_size(item) or 0
                for item in formats
                if item.get("vcodec") == "none" and item.get("acodec") != "none"
            ),
            default=0,
        )
        fitting_heights = [
            item.get("height") or 0
            for item in formats
            if item.get("vcodec") != "none"
            and _format_size(item) is not None
            and _format_size(item) + max_audio_size <= _MAX_OFFERED_SIZE
        ]

        available = []
        if fitting_heights:
            available.append("best")
        if any(height <= 720 for height in fitting_heights):
            available.append("medium")
        if any(height <= 480 for height in fitting_heights):
            available.append("low")
        return [*available, "audio", "gif"], info
    except Exception as exc:
        logger.error("Не удалось отобрать форматы по размеру: %s", exc)
        return list(DEFAULT_ACTIONS), None


@dataclass(frozen=True)
class DownloadVariant:
    label: str
    format: str
    postprocessors: tuple[dict, ...]
    output_template: str


def _height_format(height: int, *, exact_first: bool = False) -> str:
    up_to = f"bv*[height<={height}]+ba/b[height<={height}]"
    if exact_first:
        return f"bv*[height={height}]+ba/b[height={height}]/{up_to}"
    return up_to


def _height_variants(output_path: str, heights: list[int], *, exact_first: bool = False) -> list[DownloadVariant]:
    unique_heights = dict.fromkeys(height for height in heights if height > 0)
    return [
        DownloadVariant(
            label=f"{height}p",
            format=_height_format(height, exact_first=exact_first and index == 0),
            postprocessors=(),
            output_template=f"{output_path}.%(ext)s",
        )
        for index, height in enumerate(unique_heights)
    ]


def get_download_variants(task, output_path: str) -> list[DownloadVariant]:
    if task.action == "best":
        available_heights = sorted(
            {
                int(item["height"])
                for item in task.info.get("formats") or []
                if item.get("height") and item.get("vcodec", "none") != "none"
            },
            reverse=True,
        )
        best = DownloadVariant(
            label="best quality",
            format="bv*+ba/b",
            postprocessors=(),
            output_template=f"{output_path}.%(ext)s",
        )
        return [
            best,
            *_height_variants(output_path, available_heights or [4320, 2160, 1440, 1080, 720, 480, 360]),
        ]

    if task.action == "audio":
        return [
            DownloadVariant(
                label="MP3",
                format="bestaudio/best",
                postprocessors=(
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    },
                ),
                output_template=f"{output_path}.mp3",
            )
        ]

    if task.action == "res" and task.format_param:
        height = int(task.format_param)
        lower_heights = [candidate for candidate in (2160, 1440, 1080, 720, 480, 360) if candidate < height]
        return _height_variants(output_path, [height, *lower_heights], exact_first=True)

    if task.action in {"low", "gif"}:
        return _height_variants(output_path, [480, 360])

    return _height_variants(output_path, [720, 480, 360])
