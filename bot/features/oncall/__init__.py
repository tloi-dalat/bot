from typing import TYPE_CHECKING

from bot.features.oncall.handler import OncallHandler

if TYPE_CHECKING:
    from bot.client import Bot


async def setup(bot: 'Bot') -> None:
    bot.handlers.register(OncallHandler(bot))


async def teardown(bot: 'Bot') -> None:
    bot.handlers.unregister(OncallHandler.name)
