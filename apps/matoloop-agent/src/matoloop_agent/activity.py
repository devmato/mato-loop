from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from time import monotonic
from typing import Protocol

logger = logging.getLogger(__name__)
IDLE_GRACE_SECONDS = 5 * 60


class BusyResource(Protocol):
    @property
    def is_busy(self) -> bool: ...


class AgentActivity:
    """Track work and share one OS sleep assertion on the Agent event loop."""

    def __init__(
        self, acquire: Callable[[], Callable[[], None] | None], *resources: BusyResource
    ) -> None:
        self.requests: set[asyncio.Task] = set()
        self.last_active = monotonic()
        self._resources = resources
        self._acquire = acquire
        self._release: Callable[[], None] | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._active = 0
        self._warned = False

    @property
    def is_busy(self) -> bool:
        # Passive requests and open resources block shutdown, but don't renew idle
        # time or prevent native sleep. Only real work enters hold().
        return bool(self.requests or self._active) or any(r.is_busy for r in self._resources)

    @contextmanager
    def request(self) -> Iterator[None]:
        task = asyncio.current_task()
        self.requests.add(task)
        try:
            yield
        finally:
            self.requests.discard(task)

    def _cancel_release(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    @contextmanager
    def hold(self) -> Iterator[None]:
        self._cancel_release()
        if self._active == 0 and self._release is None:
            try:
                self._release = self._acquire()
                self._warned = False
            except OSError as exc:
                if not self._warned:
                    logger.warning("Idle sleep inhibition unavailable: %s", exc)
                    self._warned = True
        self._active += 1
        try:
            yield
        finally:
            self._active -= 1
            self.last_active = monotonic()
            if self._active == 0 and self._release is not None:
                self._timer = asyncio.get_running_loop().call_later(IDLE_GRACE_SECONDS, self.close)

    def close(self) -> None:
        self._cancel_release()
        release, self._release = self._release, None
        if release is not None:
            try:
                release()
            except OSError as exc:
                logger.warning("Could not release idle sleep inhibition: %s", exc)
