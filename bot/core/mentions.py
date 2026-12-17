import logging
from typing import Protocol, TYPE_CHECKING

import discord
from discord.ext import commands

from bot.core.access import Policy

if TYPE_CHECKING:
    from bot.client import Bot

log = logging.getLogger(__name__)


class MentionHandler(Protocol):
    name: str
    policy: Policy

    async def handle(self, message: discord.Message) -> None:
        ...


class HandlerRegistry:
    def __init__(self) -> None:
        self._handlers: list[MentionHandler] = []

    def register(self, handler: MentionHandler) -> None:
        if any(existing.name == handler.name for existing in self._handlers):
            raise ValueError(f'handler {handler.name} is already registered')
        self._handlers.append(handler)

    def unregister(self, name: str) -> None:
        self._handlers = [handler for handler in self._handlers if handler.name != name]

    def resolve(self, message: discord.Message) -> MentionHandler | None:
        for handler in self._handlers:
            if handler.policy.allows(message):
                return handler
        return None


def addresses(message: discord.Message, me: discord.abc.User) -> bool:
    if any(user.id == me.id for user in message.mentions):
        return True
    reference = message.reference
    resolved = reference.resolved if reference else None
    return isinstance(resolved, discord.Message) and resolved.author.id == me.id


class MentionRouter(commands.Cog):
    def __init__(self, bot: 'Bot') -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        me = self.bot.user
        if me is None or message.author.bot or message.webhook_id is not None:
            return
        if not addresses(message, me):
            return
        handler = self.bot.handlers.resolve(message)
        if handler is None:
            return
        log.info('mention %s from %s in %s', message.id, message.author.id, message.channel.id)
        async with self.bot.request_slots:
            try:
                await handler.handle(message)
            except Exception:
                log.exception('handler %s failed on message %s', handler.name, message.id)
                await message.reply('Something went wrong while answering. Check the bot logs.', mention_author=False)


async def setup(bot: 'Bot') -> None:
    await bot.add_cog(MentionRouter(bot))
