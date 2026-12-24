from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from typing import Any, Callable

from .errors import DownloadCancelledError, UserFacingError

logger = logging.getLogger(__name__)


class NonRetryableError(Exception):
    """Error wrapper for failures that must not be retried by outer operations."""


@dataclass(frozen=True)
class RetryConfig:
    max_retries: int
    initial_delay: float
    max_delay: float
    exponential_base: float = 2.0


UPLOAD_RETRY = RetryConfig(max_retries=2, initial_delay=2.0, max_delay=20.0)
# Коротко: пока задача ждёт, при MAX_CONCURRENT_DOWNLOADS=1 стоит вся очередь.
SUBTITLE_RETRY = RetryConfig(max_retries=2, initial_delay=5.0, max_delay=60.0)

_PERMANENT_ERRORS = (NonRetryableError, UserFacingError, DownloadCancelledError, FileNotFoundError)
_PERMANENT_MARKERS = (
    "404",
    "403",
    "401",
    "cancelled",
    "private",
    "age-restricted",
    "unavailable",
    "unsupported url",
    "not a valid url",
    "no video formats found",
    "requested format is not available",
    "requested format not available",
    "download timed out after",
    "conversion failed",
    "no such file",
    "invalid url",
    "bad request",
    "invalid file http url",
)


def is_retryable(exc: Exception) -> bool:
    if isinstance(exc, _PERMANENT_ERRORS):
        return False
    error_text = str(exc).lower()
    return not any(marker in error_text for marker in _PERMANENT_MARKERS)


def _delay(config: RetryConfig, attempt: int, same_errors: int) -> float:
    delay = min(config.initial_delay * config.exponential_base ** (attempt - 1), config.max_delay)
    delay *= random.uniform(0.8, 1.2)
    if same_errors > 1:
        # Одна и та же ошибка подряд - источнику нужно больше времени.
        delay *= 1.5 * same_errors
    return min(delay, config.max_delay)


def retry_operation(
    operation: Callable[[], Any],
    config: RetryConfig,
    *,
    operation_id: str,
    on_retry: Callable[[int, float], None] | None = None,
) -> Any:
    """Run ``operation`` up to ``max_retries + 1`` times, re-raising the last error."""
    same_errors = 0
    last_error_type = None

    for attempt in range(config.max_retries + 1):
        if attempt > 0:
            delay = _delay(config, attempt, same_errors)
            logger.info("%s: повтор %s/%s через %.1f с", operation_id, attempt, config.max_retries, delay)
            if on_retry:
                on_retry(attempt, delay)
            time.sleep(delay)

        try:
            return operation()
        except Exception as exc:
            same_errors = same_errors + 1 if type(exc) is last_error_type else 1
            last_error_type = type(exc)
            logger.warning(
                "%s: попытка %s/%s не удалась: %s: %s",
                operation_id, attempt + 1, config.max_retries + 1, type(exc).__name__, exc,
            )
            if attempt == config.max_retries or not is_retryable(exc):
                raise
