import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import discord

from bot.core.redact import redact

log = logging.getLogger(__name__)


class StatusLine:
    def __init__(
        self, message: discord.Message, render: Callable[[], str], interval: float = 1.5, refresh: float = 5,
    ) -> None:
        self.message = message
        self.render = render
        self.interval = interval
        self.refresh = refresh
        self.shown = message.content
        self.shown_at = time.monotonic()
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    def current(self) -> str:
        return redact(self.render())

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            if self._lock.locked():
                continue
            async with self._lock:
                await self.update()

    async def update(self) -> None:
        text = self.current()
        if text == self.shown:
            return
        stale = time.monotonic() - self.shown_at >= self.refresh
        if not stale and _without_timer(text) == _without_timer(self.shown):
            return
        try:
            await self.message.edit(content=text)
        except discord.HTTPException:
            log.warning('status line update failed', exc_info=True)
            return
        self.shown, self.shown_at = text, time.monotonic()

    @asynccontextmanager
    async def paused(self) -> AsyncIterator[None]:
        async with self._lock:
            try:
                yield
            finally:
                self.shown, self.shown_at = '', 0.0

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


def _without_timer(text: str) -> str:
    return text.rsplit(' · ', 1)[0]
