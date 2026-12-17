import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Literal, Protocol

import discord

from bot.core.parts import Artifact
from bot.core.reply import MESSAGE_LIMIT, split_text

log = logging.getLogger(__name__)

PREVIEW_LINES = 8
PREVIEW_WIDTH = 160
STATUS_WIDTH = 120
FENCE = '```'


class ToolOutcome(Protocol):
    text: str
    is_error: bool
    artifacts: list[Artifact]


@dataclass
class Segment:
    kind: Literal['thinking', 'text', 'tool', 'note']
    text: str = ''
    call_id: str = ''
    label: str = ''
    command: str = ''
    status: Literal['running', 'ok', 'error'] = 'running'
    files: list[str] = field(default_factory=list)


def _unfence(text: str) -> str:
    return text.replace(FENCE, '`​``')


def preview(text: str, lines: int = PREVIEW_LINES, width: int = PREVIEW_WIDTH) -> str:
    rows = text.rstrip().splitlines()
    shown = [row if len(row) <= width else row[:width - 1] + '…' for row in rows[-lines:]]
    hidden = len(rows) - len(shown)
    head = [f'… {hidden} more lines'] if hidden > 0 else []
    return '\n'.join(head + shown)


def render_segment(segment: Segment) -> str:
    if segment.kind == 'thinking':
        body = '\n'.join(f'> {line}' if line else '>' for line in segment.text.strip().splitlines())
        return f'-# 💭 thinking\n{body}' if body else '-# 💭 thinking…'
    if segment.kind == 'tool':
        icon = {'running': '⏳', 'ok': '✅', 'error': '⚠️'}[segment.status]
        lines = [f'{icon} **{segment.label}**', f'{FENCE}sh', f'$ {_unfence(segment.command)}']
        if segment.text:
            lines.append(_unfence(segment.text))
        lines.append(FENCE)
        lines += [f'-# 📎 {name}' for name in segment.files]
        return '\n'.join(lines)
    return segment.text.strip()


def one_line(text: str, width: int = STATUS_WIDTH) -> str:
    text = ' '.join(text.split())
    return text if len(text) <= width else text[:width - 1] + '…'


def last_sentence(text: str) -> str:
    text = text.strip()
    sentences = [part for part in re.split(r'(?<=[.!?])\s+', text) if part]
    if sentences and not text.endswith(('.', '!', '?', ':')):
        sentences.pop()
    return sentences[-1] if sentences else ''


def segment_status(segment: Segment) -> str:
    if segment.kind == 'tool':
        if segment.status == 'running':
            return f'$ {segment.command}'
        return f'{"✅" if segment.status == "ok" else "⚠️"} {segment.label}'
    if segment.kind == 'thinking':
        sentence = last_sentence(segment.text)
        return f'💭 {sentence}' if sentence else '💭 Thinking…'
    return '✍️ Writing the answer…'


def elapsed(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    return f'{minutes}:{seconds:02d}'


class LiveLog:
    def __init__(
        self,
        destination: discord.abc.Messageable,
        first: discord.Message | None = None,
        tail: bool = False,
        interval: float = 1.5,
    ) -> None:
        self.destination = destination
        self.messages: list[discord.Message] = [first] if first else []
        self.sent: list[str] = [first.content] if first else []
        self.tail = tail
        self.interval = interval
        self.segments: list[Segment] = []
        self.started = time.monotonic()
        self._dirty = asyncio.Event()
        self._closed = False
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    def status(self) -> str:
        current = next((segment for segment in reversed(self.segments) if segment.kind != 'note'), None)
        return one_line(segment_status(current)) if current else '🔎 Looking into it…'

    def status_line(self) -> str:
        checks = sum(1 for segment in self.segments if segment.kind == 'tool')
        noun = 'check' if checks == 1 else 'checks'
        return f'-# {self.status()} · {checks} {noun} · {elapsed(time.monotonic() - self.started)}'

    def render(self) -> str:
        return '\n\n'.join(filter(None, (render_segment(segment) for segment in self.segments)))

    def chunks(self) -> list[str]:
        text = self.render()
        if not text:
            return []
        if self.tail:
            tail = text[-(MESSAGE_LIMIT - 40):]
            if len(tail) < len(text):
                tail = '-# …\n' + tail.split('\n', 1)[-1]
            if tail.count(FENCE) % 2:
                tail += f'\n{FENCE}'
            return [tail]
        return split_text(text)

    async def _loop(self) -> None:
        while not self._closed:
            await self._dirty.wait()
            self._dirty.clear()
            await self.flush()
            await asyncio.sleep(self.interval)

    async def flush(self) -> None:
        async with self._lock:
            for index, chunk in enumerate(self.chunks()):
                try:
                    if index < len(self.messages):
                        if self.sent[index] != chunk:
                            await self.messages[index].edit(content=chunk)
                            self.sent[index] = chunk
                    else:
                        message = await self.destination.send(
                            chunk, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True,
                        )
                        self.messages.append(message)
                        self.sent.append(chunk)
                except discord.HTTPException:
                    log.warning('live log update failed', exc_info=True)
                    return

    def _changed(self) -> None:
        self._dirty.set()

    def _open(self, kind: Literal['thinking', 'text']) -> Segment:
        if not self.segments or self.segments[-1].kind != kind:
            self.segments.append(Segment(kind))
        return self.segments[-1]

    async def block_started(self, kind: Literal['thinking', 'text']) -> None:
        self.segments.append(Segment(kind))
        self._changed()

    async def thinking(self, delta: str) -> None:
        self._open('thinking').text += delta
        self._changed()

    async def text(self, delta: str) -> None:
        self._open('text').text += delta
        self._changed()

    async def tool_started(self, call_id: str, label: str, command: str) -> None:
        self.segments.append(Segment('tool', call_id=call_id, label=label, command=command))
        self._changed()

    async def tool_finished(self, call_id: str, result: ToolOutcome) -> None:
        for segment in self.segments:
            if segment.kind == 'tool' and segment.call_id == call_id:
                segment.status = 'error' if result.is_error else 'ok'
                segment.text = preview(result.text)
                segment.files = [artifact.filename for artifact in result.artifacts]
        self._changed()

    async def note(self, text: str) -> None:
        self.segments.append(Segment('note', text=f'-# {text}'))
        self._changed()

    async def close(self, note: str) -> None:
        self._closed = True
        if self._task:
            self._dirty.set()
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        elapsed = time.monotonic() - self.started
        self.segments.append(Segment('note', text=f'-# {note} · {elapsed:.0f}s'))
        await self.flush()
