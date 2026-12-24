from __future__ import annotations

import config

from ..utils.errors import UserFacingError

_MB = 1024 * 1024


def ensure_file_fits(file_size_bytes: int) -> None:
    """Raise if the Bot API in use would refuse a file of this size."""
    limit = min(config.MAX_FILE_SIZE, config.BOT_API_UPLOAD_LIMIT)
    if file_size_bytes > limit:
        raise UserFacingError(
            "err_file_limit",
            hint="hint_fit_limit",
            detail=f"File is too big: {file_size_bytes} bytes, limit {limit}",
            size=f"{file_size_bytes / _MB:.0f}",
            limit=f"{limit / _MB:.0f}",
        )


def collect_playlist_entries(info: dict) -> list[dict]:
    entries = info.get("entries") or []
    resolved_entries: list[dict] = []
    for entry in entries:
        if not entry:
            continue
        entry_url = entry.get("webpage_url") or entry.get("url")
        if not entry_url:
            continue
        normalized_entry = dict(entry)
        normalized_entry["resolved_url"] = entry_url
        resolved_entries.append(normalized_entry)
    return resolved_entries
