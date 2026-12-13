"""Error classification, bounded retry with exponential backoff + jitter, circuit breakers."""
from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, TypeVar

T = TypeVar("T")


class ErrorClass(str, Enum):
    NETWORK_TIMEOUT = "NETWORK_TIMEOUT"
    RATE_LIMIT = "RATE_LIMIT"
    TEMPORARY_SERVER_FAILURE = "TEMPORARY_SERVER_FAILURE"
    AUTHENTICATION_FAILURE = "AUTHENTICATION_FAILURE"
    INVALID_INPUT = "INVALID_INPUT"
    PERMANENT_FAILURE = "PERMANENT_FAILURE"
    AWAITING_CREDENTIALS = "AWAITING_CREDENTIALS"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"


RETRYABLE = {ErrorClass.NETWORK_TIMEOUT, ErrorClass.RATE_LIMIT, ErrorClass.TEMPORARY_SERVER_FAILURE}


class ProviderError(Exception):
    def __init__(self, message: str, error_class: ErrorClass, status_code: int | None = None):
        super().__init__(message)
        self.error_class = error_class
        self.status_code = status_code

    @property
    def retryable(self) -> bool:
        return self.error_class in RETRYABLE


class AwaitingCredentials(ProviderError):
    def __init__(self, provider: str, missing: list[str]):
        super().__init__(f"{provider} awaiting credentials: {', '.join(missing)}", ErrorClass.AWAITING_CREDENTIALS)
        self.missing = missing


def classify_http_status(status: int) -> ErrorClass:
    if status == 429:
        return ErrorClass.RATE_LIMIT
    if status in (401, 403):
        return ErrorClass.AUTHENTICATION_FAILURE
    if status in (400, 404, 409, 422):
        return ErrorClass.INVALID_INPUT
    if status >= 500:
        return ErrorClass.TEMPORARY_SERVER_FAILURE
    return ErrorClass.PERMANENT_FAILURE


def classify_exception(exc: Exception) -> ErrorClass:
    if isinstance(exc, ProviderError):
        return exc.error_class
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return ErrorClass.NETWORK_TIMEOUT
    if "connect" in name or "network" in name:
        return ErrorClass.NETWORK_TIMEOUT
    return ErrorClass.PERMANENT_FAILURE


def retry_call(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Retry only retryable failures; never retries invalid input / auth / permanent errors."""
    last: Exception | None = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if classify_exception(exc) not in RETRYABLE or i == attempts - 1:
                raise
            delay = min(max_delay, base_delay * (2**i))
            sleep(delay * (0.5 + random.random() / 2))
    assert last is not None
    raise last


@dataclass
class CircuitBreaker:
    name: str
    failure_threshold: int = 5
    cooldown_seconds: float = 60.0
    clock: Callable[[], float] = time.monotonic
    _failures: int = 0
    _opened_at: float | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def state(self) -> str:
        with self._lock:
            if self._opened_at is None:
                return "CLOSED"
            if self.clock() - self._opened_at >= self.cooldown_seconds:
                return "HALF_OPEN"
            return "OPEN"

    def call(self, fn: Callable[[], T]) -> T:
        if self.state == "OPEN":
            raise ProviderError(f"circuit {self.name} open", ErrorClass.CIRCUIT_OPEN)
        try:
            result = fn()
        except Exception as exc:
            # Invalid input is the caller's fault, not the provider's health.
            if classify_exception(exc) != ErrorClass.INVALID_INPUT:
                self.record_failure()
            raise
        self.record_success()
        return result

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold:
                self._opened_at = self.clock()

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None
