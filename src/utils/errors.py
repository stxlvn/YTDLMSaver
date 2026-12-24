"""Failures and how they are explained to the user.

Exception texts are technical (for the log). What the user sees is always a
locales.json key: either carried by UserFacingError or picked by classify_error
from the text of a third-party error (yt-dlp, Telegram, ffmpeg).
"""
from __future__ import annotations

import config

from .i18n import Text, i18n


class UserFacingError(Exception):
    """The cause is known, so the message must not be guessed from the text."""

    def __init__(self, key: str, *, detail: str | None = None, hint: str | None = None, **params):
        super().__init__(detail or key)
        self.text = Text(key, params)
        self.hint = hint


class DownloadCancelledError(RuntimeError):
    """The user pressed Cancel: nothing to retry, nothing to report."""


# (markers, message key, hint key), matched top to bottom against the lowercased
# error text. The first hit wins, so specific markers stay above generic ones:
# "sign in to confirm your age" above "sign in to confirm", and so on.
_ERROR_RULES: tuple[tuple[tuple[str, ...], str, str | None], ...] = (
    (("ffmpeg is not installed", "ffmpeg not found"), "err_ffmpeg_missing", None),
    (("ffmpeg", "conversion failed"), "err_conversion", None),
    (config.AGE_RESTRICTION_MARKERS, "err_age_restricted", None),
    (("sign in to confirm", "http error 403", "forbidden"), "err_source_forbidden", None),
    (("in your country",), "err_blocked", None),
    (("unavailable",), "err_unavailable", None),
    (("private",), "err_private", None),
    (("blocked",), "err_blocked", None),
    (("restricted",), "err_restricted", None),
    (("removed", "404"), "err_unavailable", None),
    (("file not found",), "err_download", None),
    (("timeout",), "err_timeout", "hint_try_lower"),
    (("killed by server", "exit code -9", "signal 9"), "err_resources", "hint_already_lower"),
    (("429", "too many requests"), "err_rate_limit", "hint_wait"),
    (("connection", "network", "refused", "winerror 10061"), "err_network", None),
    (("timed out", "made no progress"), "err_timeout", "hint_try_lower"),
    (("failed to decode object", "clientdecodeerror"), "err_upload", None),
    (("subtitles",), "err_subs", None),
    (("thumbnail",), "err_thumb", None),
    (("gif",), "err_gif", None),
    (("invalid", "malformed"), "err_invalid_url", "hint_open_browser"),
    (("file too large", "entity too large", "file is too big"), "err_file_too_large", "hint_fit_limit"),
    (
        ("requested format is not available", "requested format not available", "no video formats found"),
        "err_quality",
        "hint_other_quality",
    ),
)

_INSTAGRAM_LOGIN_MARKERS = ("empty media response", "login", "cookies", "not accessible")


def classify_error(error_text: str) -> tuple[str, str | None]:
    """Locale keys (message, hint) for the text of a third-party error."""
    lowered = error_text.lower()
    for markers, key, hint in _ERROR_RULES:
        if any(marker in lowered for marker in markers):
            return key, hint
    return "err_unknown", None


def describe_error(error: BaseException | str, chat_id) -> str:
    """The message for the user, in the language of the chat."""
    if isinstance(error, UserFacingError):
        message, hint = error.text.render(chat_id), error.hint
    else:
        key, hint = classify_error(str(error))
        message = i18n.get(chat_id, key)
    return f"{message}\n{i18n.get(chat_id, hint)}" if hint else message


def describe_link_error(error_text: str | None, chat_id) -> tuple[str, list[str]]:
    """Title and lines of the panel shown when a link could not be read."""
    lowered = (error_text or "").lower()
    if "instagram" in lowered and any(marker in lowered for marker in _INSTAGRAM_LOGIN_MARKERS):
        title, description = "err_link_instagram_title", "err_link_instagram_desc"
    elif "private" in lowered:
        title, description = "err_link_private_title", "err_link_private_desc"
    elif "unsupported url" in lowered or "not a valid url" in lowered:
        title, description = "err_link_unsupported_title", "err_link_unsupported_desc"
    else:
        title, description = "err_link_unreadable_title", "err_link_unreadable_desc"
    return i18n.get(chat_id, title), i18n.get(chat_id, description).split("\n")
