import asyncio
import logging

import discord
from discord.ext import commands

from bot.config import Settings
from bot.core.health import HealthServer
from bot.core.mentions import HandlerRegistry
from bot.services import Services

log = logging.getLogger(__name__)

CORE_EXTENSIONS = ('bot.core.mentions',)


class Bot(commands.Bot):
    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
            allowed_mentions=discord.AllowedMentions.none(),
            max_messages=500,
        )
        self.settings = settings
        self.handlers = HandlerRegistry()
        self.request_slots = asyncio.Semaphore(settings.max_concurrent_requests)
        self.services: Services
        self.health = HealthServer(self, settings.health_port)

    async def setup_hook(self) -> None:
        self.services = Services(self.settings)
        self.services.start()
        extensions = [*CORE_EXTENSIONS, *(f'bot.features.{name}' for name in self.settings.features)]
        for extension in extensions:
            await self.load_extension(extension)
            log.info('loaded %s', extension)
        for guild_id in self.settings.guild_ids:
            guild = discord.Object(id=guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info('synced %d app commands to guild %s', len(synced), guild_id)
        await self.health.start()

    async def on_ready(self) -> None:
        log.info('ready as %s (%s) in %d guilds', self.user, self.user.id if self.user else '?', len(self.guilds))

    async def on_message(self, message: discord.Message) -> None:
        return None

    async def close(self) -> None:
        await self.health.stop()
        await super().close()
        services = getattr(self, 'services', None)
        if services is not None:
            await services.close()
