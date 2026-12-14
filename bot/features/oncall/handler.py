import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import discord

from bot.ai.tools import Toolbox
from bot.core.access import Policy
from bot.core.attachments import AttachmentLimits
from bot.core.conversation import build_turns, strip_mention
from bot.core.live import LiveLog
from bot.core.parts import TextPart
from bot.core.reply import Reply, deliver
from bot.features.oncall.prompt import system_prompt
from bot.features.oncall.tools import build_tools

if TYPE_CHECKING:
    from bot.client import Bot

log = logging.getLogger(__name__)

ICT = timezone(timedelta(hours=7))
ANSWER_TIMEOUT = 300
WORKING = '-# 🔎 Looking into it, follow along in the thread…'
WORKING_INLINE = '-# 🔎 Looking into it…'


def clock(now: datetime) -> str:
    return f'(Now: {now:%Y-%m-%d %H:%M} UTC, {now.astimezone(ICT):%H:%M} ICT.)'


def thread_name(message: discord.Message, me: discord.abc.User) -> str:
    question = ' '.join(strip_mention(message, me).split()) or 'question'
    name = f'{message.author.display_name}: {question}'
    return name if len(name) <= 90 else name[:89] + '…'


class OncallHandler:
    name = 'oncall'

    def __init__(self, bot: 'Bot') -> None:
        self.bot = bot
        settings = bot.settings
        self.policy = Policy(
            channel_ids=settings.oncall.channel_ids,
            role_ids=settings.oncall.role_ids,
            user_ids=settings.oncall.user_ids,
        )
        self.toolbox = Toolbox(build_tools(bot.services, settings))
        self.system = system_prompt(settings)
        self.limits = AttachmentLimits()

    async def _live_log(self, message: discord.Message, me: discord.abc.User) -> tuple[discord.Message, LiveLog]:
        allowed = discord.AllowedMentions.none()
        if isinstance(message.channel, discord.TextChannel):
            placeholder = await message.reply(WORKING, mention_author=False, allowed_mentions=allowed)
            try:
                thread = await placeholder.create_thread(name=thread_name(message, me), auto_archive_duration=1440)
                return placeholder, LiveLog(thread)
            except discord.HTTPException:
                log.warning('could not create a thread, showing progress inline', exc_info=True)
                await placeholder.edit(content=WORKING_INLINE)
                return placeholder, LiveLog(message.channel, first=placeholder, tail=True)
        placeholder = await message.reply(WORKING_INLINE, mention_author=False, allowed_mentions=allowed)
        return placeholder, LiveLog(message.channel, first=placeholder, tail=True)

    async def handle(self, message: discord.Message) -> None:
        settings = self.bot.settings
        me = message.guild.me if message.guild else self.bot.user
        turns = await build_turns(message, me, settings.history_limit, self.limits)
        if not turns:
            return
        turns[-1].parts.insert(0, TextPart(clock(datetime.now(timezone.utc))))
        placeholder, live = await self._live_log(message, me)
        live.start()
        try:
            async with asyncio.timeout(ANSWER_TIMEOUT):
                result = await self.bot.services.agent.run(
                    self.system, turns, self.toolbox, settings.oncall.max_tool_calls, live,
                )
        except TimeoutError:
            await live.close('⚠️ timed out')
            await placeholder.edit(content=f'Gave up after {ANSWER_TIMEOUT} seconds. Ask something narrower.')
            return
        except Exception:
            log.exception('oncall failed on message %s', message.id)
            await live.close('⚠️ failed')
            await placeholder.edit(content='Something went wrong while answering. Check the bot logs.')
            return
        await live.close(f'✅ done · {len(result.checks)} checks')
        await deliver(placeholder, Reply(result.text, result.artifacts, result.footer()))
