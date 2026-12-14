from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from bot.client import Bot


class HealthServer:
    def __init__(self, bot: 'Bot', port: int) -> None:
        self.bot = bot
        self.port = port
        self.runner: web.AppRunner | None = None

    async def healthz(self, _: web.Request) -> web.Response:
        if self.bot.is_closed() or not self.bot.is_ready():
            return web.Response(status=503, text='not ready')
        return web.Response(text='ok')

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get('/healthz', self.healthz)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, '0.0.0.0', self.port).start()

    async def stop(self) -> None:
        if self.runner:
            await self.runner.cleanup()
