import logging
from datetime import datetime, time, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

from bot.ai.tools import Toolbox
from bot.core.attachments import to_file
from bot.core.parts import Artifact, TextPart, Turn
from bot.core.reply import MESSAGE_LIMIT
from bot.insights.health import collect

if TYPE_CHECKING:
    from bot.client import Bot

log = logging.getLogger(__name__)

SYSTEM = """You write the daily health report for the {environment} cluster of a small platform (an online judge, \
an online quiz and a few internal tools on single-node k3s managed by Argo CD). You get a snapshot of checks.

Format, in Discord markdown, under 1200 characters, no tables:
- First line: a verdict. "✅ All good", "⚠️ Worth a look" or "🔴 Needs action", then a few words why.
- Then short bullets, only for things that matter: alerts that are still firing, crash loops or OOM kills, \
headroom above about 80%, failed or degraded Argo CD apps, and notable deploys.
- Do not list checks that are fine one by one; one line saying the rest looks normal is enough.
- If a check could not run, say so in one bullet.
- Give times in UTC and ICT (UTC+7)."""


def parse_time(value: str, zone: str) -> time:
    hours, minutes = (int(part) for part in value.split(':'))
    return time(hour=hours, minute=minutes, tzinfo=ZoneInfo(zone))


class HealthReport(commands.Cog):
    def __init__(self, bot: 'Bot') -> None:
        self.bot = bot
        settings = bot.settings
        self.channel_id = settings.health_report_channel_id
        self.system = SYSTEM.format(environment=settings.environment)
        self.daily = tasks.loop(time=parse_time(settings.health_report_time, settings.health_report_timezone))(
            self.post,
        )
        self.daily.before_loop(self.bot.wait_until_ready)

    async def cog_load(self) -> None:
        if self.channel_id:
            self.daily.start()
            log.info('health report scheduled at %s', self.daily.time)

    async def cog_unload(self) -> None:
        self.daily.cancel()

    async def write(self) -> tuple[str, str]:
        snapshot = await collect(self.bot.services, self.bot.settings)
        turns = [Turn('user', [TextPart(snapshot)])]
        result = await self.bot.services.agent.run(self.system, turns, Toolbox([]), 0)
        return result.text, snapshot

    async def post(self) -> None:
        channel = self.bot.get_channel(self.channel_id) if self.channel_id else None
        if not isinstance(channel, discord.abc.Messageable):
            log.warning('health report channel %s not found', self.channel_id)
            return
        now = datetime.now(timezone.utc)
        try:
            text, snapshot = await self.write()
        except Exception:
            log.exception('health report failed')
            await channel.send('⚠️ The daily health report failed. Check the bot logs.')
            return
        footer = f'-# daily health report · {self.bot.settings.environment} · {now:%Y-%m-%d %H:%M} UTC'
        body = text.strip()[:MESSAGE_LIMIT - len(footer) - 2]
        artifact = Artifact(f'health-{now:%Y-%m-%d}.md', snapshot.encode(), 'Raw health checks')
        await channel.send(
            f'{body}\n{footer}', file=to_file(artifact), allowed_mentions=discord.AllowedMentions.none(),
        )
