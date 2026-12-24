import pytest

from src.core.access import ensure_file_fits
from src.utils.errors import (
    DownloadCancelledError,
    UserFacingError,
    classify_error,
    describe_error,
    describe_link_error,
)
from src.utils.i18n import i18n
from src.utils.retry_manager import NonRetryableError, is_retryable


@pytest.fixture(autouse=True)
def languages(monkeypatch):
    monkeypatch.setattr(i18n, "user_langs", {"1": "ru", "2": "en", "3": "es"})


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("ERROR: Sign in to confirm your age. This video may be inappropriate", "err_age_restricted"),
        ("ERROR: Sign in to confirm you're not a bot", "err_source_forbidden"),
        ("unable to download video data: HTTP Error 403: Forbidden", "err_source_forbidden"),
        ("ERROR: Video unavailable. This video is private", "err_unavailable"),
        ("The uploader has not made this video available in your country", "err_blocked"),
        ("Download timed out after 1800 seconds", "err_timeout"),
        ("Download made no progress for 300 seconds", "err_timeout"),
        ("Download failed, a process was killed by server. Last error: 480p: x", "err_resources"),
        ("HTTP Error 429: Too Many Requests", "err_rate_limit"),
        ("Connection reset by peer", "err_network"),
        ("Requested format is not available", "err_quality"),
        ("Telegram server says - Request Entity Too Large", "err_file_too_large"),
        ("Postprocessing: ffprobe and ffmpeg not found", "err_ffmpeg_missing"),
        ("Postprocessing: Conversion failed!", "err_conversion"),
        ("720p: file not found after download (<empty>)", "err_download"),
        ("something new", "err_unknown"),
    ],
)
def test_classify_error(error, expected):
    assert classify_error(error)[0] == expected


def test_error_is_described_in_the_language_of_the_chat():
    messages = {describe_error("HTTP Error 429: Too Many Requests", chat_id) for chat_id in (1, 2, 3)}
    assert len(messages) == 3
    assert "Too many requests" in describe_error("HTTP Error 429: Too Many Requests", 2)
    assert "\n💡" in describe_error("HTTP Error 429: Too Many Requests", 2)


def test_user_facing_error_is_not_guessed_from_its_text():
    # "private" in the detail must not turn it into "this is a private video".
    error = UserFacingError("err_ig_blocked", detail="the post is private or gallery-dl timed out")
    assert describe_error(error, 2) == i18n.get(2, "err_ig_blocked")


def test_file_limit_names_both_sizes(monkeypatch):
    monkeypatch.setattr("config.BOT_API_UPLOAD_LIMIT", 50 * 1024 * 1024)
    ensure_file_fits(50 * 1024 * 1024)
    with pytest.raises(UserFacingError) as excinfo:
        ensure_file_fits(120 * 1024 * 1024)
    message = describe_error(excinfo.value, 2)
    assert "120 MB" in message and "50 MB" in message


@pytest.mark.parametrize(
    ("error", "title"),
    [
        ("[Instagram] abc: Instagram sent an empty media response", "Instagram restricted access"),
        ("This video is private", "Private video"),
        ("Unsupported URL: https://example.com", "Unsupported link"),
        (None, "Could not read the link"),
    ],
)
def test_describe_link_error(error, title):
    assert describe_link_error(error, 2)[0] == title


def test_only_transient_errors_are_retried():
    assert is_retryable(RuntimeError("Connection reset by peer"))
    assert is_retryable(RuntimeError("HTTP Error 429: Too Many Requests"))
    assert not is_retryable(RuntimeError("HTTP Error 403: Forbidden"))
    for error in (
        DownloadCancelledError("stop"),
        UserFacingError("err_gif"),
        NonRetryableError("no"),
        FileNotFoundError("no"),
    ):
        assert not is_retryable(error)
