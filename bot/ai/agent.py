import asyncio
import base64
import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from anthropic import AsyncAnthropic

from bot.ai.tools import ToolResult, Toolbox
from bot.core.parts import Artifact, DocumentPart, ImagePart, Part, TextPart, Turn

log = logging.getLogger(__name__)

LIMIT_NOTE = 'Tool call limit reached. Answer now with what you have and say what you could not check.'


class Observer(Protocol):
    async def block_started(self, kind: Literal['thinking', 'text']) -> None:
        ...

    async def thinking(self, delta: str) -> None:
        ...

    async def text(self, delta: str) -> None:
        ...

    async def tool_started(self, call_id: str, label: str, command: str) -> None:
        ...

    async def tool_finished(self, call_id: str, result: ToolResult) -> None:
        ...


class NullObserver:
    async def block_started(self, kind: Literal['thinking', 'text']) -> None:
        return None

    async def thinking(self, delta: str) -> None:
        return None

    async def text(self, delta: str) -> None:
        return None

    async def tool_started(self, call_id: str, label: str, command: str) -> None:
        return None

    async def tool_finished(self, call_id: str, result: ToolResult) -> None:
        return None


@dataclass
class AgentResult:
    text: str
    artifacts: list[Artifact] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)

    def footer(self, limit: int = 300) -> str:
        if not self.checks:
            return ''
        counts = Counter(self.checks)
        items = [label if count == 1 else f'{label} ×{count}' for label, count in counts.items()]
        text = 'checked: ' + ' · '.join(items)
        return text if len(text) <= limit else text[:limit - 1] + '…'


def _b64(data: bytes) -> str:
    return base64.standard_b64encode(data).decode('ascii')


def part_block(part: Part) -> dict[str, Any]:
    if isinstance(part, ImagePart):
        return {'type': 'image', 'source': {'type': 'base64', 'media_type': part.media_type, 'data': _b64(part.data)}}
    if isinstance(part, DocumentPart):
        return {
            'type': 'document',
            'title': part.name,
            'source': {'type': 'base64', 'media_type': part.media_type, 'data': _b64(part.data)},
        }
    return {'type': 'text', 'text': part.text or '(empty)'}


def turn_message(turn: Turn) -> dict[str, Any]:
    return {'role': turn.role, 'content': [part_block(part) for part in turn.parts]}


def assistant_blocks(content: list[Any]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for block in content:
        if block.type == 'thinking':
            blocks.append({'type': 'thinking', 'thinking': block.thinking, 'signature': block.signature})
        elif block.type == 'redacted_thinking':
            blocks.append({'type': 'redacted_thinking', 'data': block.data})
        elif block.type == 'text':
            blocks.append({'type': 'text', 'text': block.text})
        elif block.type == 'tool_use':
            blocks.append({'type': 'tool_use', 'id': block.id, 'name': block.name, 'input': block.input})
    return blocks


def _result_block(tool_use_id: str, result: ToolResult) -> dict[str, Any]:
    content: list[dict[str, Any]] = [part_block(TextPart(result.text))]
    content += [part_block(image) for image in result.images]
    return {'type': 'tool_result', 'tool_use_id': tool_use_id, 'content': content, 'is_error': result.is_error}


class Agent:
    def __init__(
        self,
        client: AsyncAnthropic,
        model: str,
        max_tokens: int,
        thinking: dict[str, Any] | None = None,
        effort: str | None = None,
    ) -> None:
        self.client = client
        self.model = model
        self.max_tokens = max_tokens
        self.thinking = thinking
        self.effort = effort

    def _options(self) -> dict[str, Any]:
        options: dict[str, Any] = {}
        if self.thinking:
            options['thinking'] = self.thinking
        if self.effort:
            options['output_config'] = {'effort': self.effort}
        return options

    @staticmethod
    def _tool_options(toolbox: Toolbox, can_call: bool) -> dict[str, Any]:
        schemas = toolbox.schemas()
        if not schemas:
            return {}
        return {'tools': schemas, 'tool_choice': {'type': 'auto'} if can_call else {'type': 'none'}}

    async def _stream(self, request: dict[str, Any], observer: Observer) -> Any:
        async with self.client.messages.stream(**request) as stream:
            async for event in stream:
                if event.type == 'content_block_start' and event.content_block.type in ('thinking', 'text'):
                    await observer.block_started(event.content_block.type)
                elif event.type == 'content_block_delta':
                    if event.delta.type == 'thinking_delta':
                        await observer.thinking(event.delta.thinking)
                    elif event.delta.type == 'text_delta':
                        await observer.text(event.delta.text)
            return await stream.get_final_message()

    async def _call_tool(
        self, toolbox: Toolbox, use: Any, observer: Observer,
    ) -> ToolResult:
        arguments = dict(use.input)
        await observer.tool_started(use.id, toolbox.label(use.name, arguments), toolbox.command(use.name, arguments))
        result = await toolbox.call(use.name, arguments)
        await observer.tool_finished(use.id, result)
        return result

    async def run(
        self,
        system: str,
        turns: list[Turn],
        toolbox: Toolbox,
        max_tool_calls: int,
        observer: Observer | None = None,
    ) -> AgentResult:
        observer = observer or NullObserver()
        messages = [turn_message(turn) for turn in turns]
        result = AgentResult(text='')
        calls = 0
        while True:
            can_call = calls < max_tool_calls
            response = await self._stream(
                {
                    'model': self.model,
                    'max_tokens': self.max_tokens,
                    'system': system,
                    'messages': messages,
                    'cache_control': {'type': 'ephemeral'},
                    **self._tool_options(toolbox, can_call),
                    **self._options(),
                },
                observer,
            )
            usage = response.usage
            log.info(
                'model %s stop=%s in=%s out=%s cache_read=%s',
                response.model, response.stop_reason, usage.input_tokens, usage.output_tokens,
                usage.cache_read_input_tokens,
            )
            messages.append({'role': 'assistant', 'content': assistant_blocks(response.content)})
            uses = [block for block in response.content if block.type == 'tool_use']
            if response.stop_reason != 'tool_use' or not uses:
                result.text = '\n'.join(block.text for block in response.content if block.type == 'text').strip()
                if response.stop_reason == 'max_tokens':
                    result.text += '\n\n(Answer cut off at the length limit.)'
                return result
            allowed = uses[:max(0, max_tool_calls - calls)]
            calls += len(allowed)
            outcomes = await asyncio.gather(*(self._call_tool(toolbox, use, observer) for use in allowed))
            blocks = []
            for use, outcome in zip(allowed, outcomes):
                result.checks.append(toolbox.label(use.name, dict(use.input)))
                result.artifacts.extend(outcome.artifacts)
                blocks.append(_result_block(use.id, outcome))
            for use in uses[len(allowed):]:
                blocks.append(_result_block(use.id, ToolResult(LIMIT_NOTE, is_error=True)))
            if calls >= max_tool_calls:
                blocks.append({'type': 'text', 'text': LIMIT_NOTE})
            messages.append({'role': 'user', 'content': blocks})
