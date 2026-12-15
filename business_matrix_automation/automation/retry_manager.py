"""Retry and backoff management for AI API calls and Excel file locking."""

from __future__ import annotations

import logging
import random
import time
from typing import Callable, Tuple, Type, TypeVar

from excel.excel_updater import WorkbookLockedError

logger = logging.getLogger("business_matrix.retry_manager")

T = TypeVar("T")

NON_RETRYABLE_PATTERNS = (
    "api_key",
    "is not configured",
    "authentication",
    "invalid x-api-key",
    "incorrect api key",
    "invalid_api_key",
    "error code: 401",
    "permission denied",
    "unsupported ai provider",
    "404 not_found",
    "no longer available",
)


def is_retryable_exception(exc: Exception) -> bool:
    """Return True if the exception is transient (rate limit, timeout, network, file lock)."""
    if isinstance(exc, WorkbookLockedError):
        return True
    msg = str(exc).lower()
    if any(pattern in msg for pattern in NON_RETRYABLE_PATTERNS):
        return False
    return True


class RetryManager:
    """Executes callables with exponential backoff + jitter."""

    def __init__(self, max_retries: int = 3, base_delay: float = 2.0, max_delay: float = 60.0) -> None:
        self.max_retries = max(1, max_retries)
        self.base_delay = max(0.2, base_delay)
        self.max_delay = max_delay

    def run_with_retry(
        self,
        func: Callable[[], T],
        label: str = "operation",
        on_retry: Callable[[int, Exception, float], None] | None = None,
    ) -> Tuple[T, int]:
        """Run func up to max_retries times. Returns (result, attempts_used)."""
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                return func(), attempt
            except Exception as exc:
                last_exc = exc
                if attempt >= self.max_retries or not is_retryable_exception(exc):
                    raise
                delay = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
                jitter = random.uniform(0.0, 0.4 * delay)
                sleep_seconds = round(delay + jitter, 2)
                logger.warning(
                    "Retry %d/%d for %s after error: %s (waiting %.2fs)",
                    attempt,
                    self.max_retries,
                    label,
                    exc,
                    sleep_seconds,
                )
                if on_retry:
                    on_retry(attempt, exc, sleep_seconds)
                time.sleep(sleep_seconds)

        assert last_exc is not None
        raise last_exc
