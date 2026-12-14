from typing import TYPE_CHECKING

from bot.features.health.report import HealthReport

if TYPE_CHECKING:
    from bot.client import Bot


async def setup(bot: 'Bot') -> None:
    await bot.add_cog(HealthReport(bot))
