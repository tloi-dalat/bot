import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import discord

from bot.ai.tools import ToolError, Toolbox
from bot.core import approval
from bot.core.access import Policy
from bot.core.attachments import AttachmentLimits
from bot.core.conversation import build_turns, strip_mention
from bot.core.live import LiveLog
from bot.core.parts import TextPart, Turn
from bot.core.redact import redact
from bot.core.reply import Reply, deliver
from bot.core.status import StatusLine
from bot.features.oncall.context import Request, current
from bot.features.oncall.memory_tools import format_recall, recall_label
from bot.features.oncall.prompt import system_prompt
from bot.features.oncall.tools import build_tools
from bot.services.memory import Conversation

if TYPE_CHECKING:
    from bot.client import Bot

log = logging.getLogger(__name__)

ICT = timezone(timedelta(hours=7))
ANSWER_TIMEOUT = 600
WORKING = '-# 🔎 Looking into it, follow along in the thread…'
WORKING_INLINE = '-# 🔎 Looking into it…'


def clock(now: datetime) -> str:
    return f'(Now: {now:%Y-%m-%d %H:%M} UTC, {now.astimezone(ICT):%H:%M} ICT.)'


def recall_query(turns: list[Turn], limit: int = 2000) -> str:
    return '\n'.join(turn.plain for turn in turns if turn.role == 'user' and turn.plain)[-limit:]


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

    async def _approve(self, text: str, live: LiveLog, status: StatusLine | None) -> tuple[bool, str]:
        if status is None:
            return await approval.ask(live.destination, self.policy, text)
        await live.note('🔐 waiting for approval in the channel')
        async with status.paused():
            approved, who = await approval.ask_on(status.message, status.current(), self.policy, text)
        verdict = f'✅ approved by {who}' if approved else f'❌ denied by {who}' if who else '⌛ not approved in time'
        await live.note(verdict)
        return approved, who

    async def _recall(self, turns: list[Turn], live: LiveLog) -> str:
        memory = self.bot.services.memory
        if not memory.enabled:
            return ''
        try:
            recall = await memory.recall(recall_query(turns))
        except ToolError:
            log.warning('memory recall failed', exc_info=True)
            await live.note('⚠️ memory unavailable')
            return ''
        label = recall_label(recall)
        if not label:
            return ''
        intro = 'From memory (past incidents and saved notes; hints only, check them against live data):'
        turns[-1].parts.insert(1, TextPart(f'{intro}\n{format_recall(recall)}'))
        await live.note(f'🧠 remembered {label}')
        return label

    async def handle(self, message: discord.Message) -> None:
        settings = self.bot.settings
        me = message.guild.me if message.guild else self.bot.user
        turns = await build_turns(message, me, settings.history_limit, self.limits)
        if not turns:
            return
        turns[-1].parts.insert(0, TextPart(clock(datetime.now(timezone.utc))))
        placeholder, live = await self._live_log(message, me)
        live.start()
        thread = live.destination if isinstance(live.destination, discord.Thread) else None
        thread_url = thread.jump_url if thread else placeholder.jump_url
        status = StatusLine(placeholder, live.status_line) if thread else None
        token = current.set(Request(
            author_id=message.author.id,
            message_url=message.jump_url,
            thread_url=thread_url,
            approve=lambda text: self._approve(text, live, status),
        ))
        try:
            if status:
                status.start()
            try:
                remembered = await self._recall(turns, live)
                async with asyncio.timeout(ANSWER_TIMEOUT):
                    result = await self.bot.services.agent.run(
                        self.system, turns, self.toolbox, settings.oncall.max_tool_calls, live,
                    )
            finally:
                if status:
                    await status.stop()
        except TimeoutError:
            await live.close('⚠️ timed out')
            await placeholder.edit(content=f'Gave up after {ANSWER_TIMEOUT} seconds. Ask something narrower.')
            return
        except Exception:
            log.exception('oncall failed on message %s', message.id)
            await live.close('⚠️ failed')
            await placeholder.edit(content='Something went wrong while answering. Check the bot logs.')
            return
        finally:
            current.reset(token)
        await live.close(f'✅ done · {len(result.checks)} checks')
        footer = ' · '.join(filter(None, [result.footer(), f'memory: {remembered}' if remembered else '']))
        await deliver(placeholder, Reply(result.text, result.artifacts, footer))
        await self._log(message, turns[-1].plain, result.text, thread_url)

    async def _log(self, message: discord.Message, question: str, answer: str, thread_url: str) -> None:
        memory = self.bot.services.memory
        if not memory.enabled:
            return
        try:
            await memory.log_conversation(Conversation(
                feature=self.name, user_id=message.author.id, channel_id=message.channel.id,
                message_url=message.jump_url, thread_url=thread_url,
                question=redact(question) or '(attachment only)', answer=redact(answer),
            ), self.bot.settings.conversation_retention_days)
        except Exception:
            log.warning('could not log the conversation', exc_info=True)
