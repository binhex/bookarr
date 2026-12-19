"""Global request pacing for outbound IRC traffic."""

from __future__ import annotations

import threading
import time
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from bookarr.config import WaitConfig


class RequestClass(StrEnum):
    """Outbound request class that selects the pacing interval."""

    SEARCH = "search"
    DOWNLOAD = "download"


class RequestPacer:
    """Space outbound requests by the current class interval since the last request."""

    def __init__(
        self,
        wait: WaitConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._wait = wait
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._last_dispatch_at: float | None = None

    def acquire(self, request_class: RequestClass) -> None:
        """Wait until a request of request_class may be dispatched, then record it."""
        with self._lock:
            if request_class is RequestClass.SEARCH:
                interval = self._wait.search_seconds
            else:
                interval = self._wait.download_seconds
            if self._last_dispatch_at is not None:
                self._sleeper(max(0.0, interval - (self._clock() - self._last_dispatch_at)))
            self._last_dispatch_at = self._clock()
