from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def ffmpeg_ydl_opts() -> dict:
    """Tell yt-dlp where ffmpeg is, if it is installed."""
    ffmpeg_path = shutil.which("ffmpeg")
    return {"ffmpeg_location": str(Path(ffmpeg_path).parent)} if ffmpeg_path else {}


def run_ffmpeg(args: list[str], timeout: int) -> None:
    """Run ffmpeg; subprocess.run kills the process when the timeout expires."""
    completed = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", *args], capture_output=True, timeout=timeout
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.decode(errors="replace"))
