import asyncio

import redis.asyncio as redis
from redis.exceptions import RedisError

from bot.ai.tools import ToolError


class CeleryQueue:
    def __init__(self, host: str, port: int, db: int, password: str, queue: str) -> None:
        self.queue = queue
        self.client = redis.Redis(
            host=host, port=port, db=db, password=password or None,
            socket_timeout=5, socket_connect_timeout=5,
        )

    async def length(self) -> int:
        try:
            return int(await self.client.llen(self.queue))
        except RedisError as error:
            raise ToolError(f'Could not read the Celery queue: {error}') from error

    async def sample(self, interval: float) -> tuple[int, int]:
        first = await self.length()
        await asyncio.sleep(interval)
        return first, await self.length()

    async def close(self) -> None:
        await self.client.aclose()
