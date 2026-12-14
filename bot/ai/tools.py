import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from bot.core.parts import Artifact, ImagePart

log = logging.getLogger(__name__)


@dataclass
class ToolResult:
    text: str
    images: list[ImagePart] = field(default_factory=list)
    artifacts: list[Artifact] = field(default_factory=list)
    is_error: bool = False


class ToolError(Exception):
    pass


ToolFunc = Callable[..., Awaitable[ToolResult | str]]
LabelFunc = Callable[[dict[str, Any]], str]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, dict[str, Any]]
    required: tuple[str, ...]
    func: ToolFunc
    label: LabelFunc
    command: LabelFunc
    timeout: float | None = None

    def schema(self) -> dict[str, Any]:
        return {
            'name': self.name,
            'description': self.description,
            'input_schema': {
                'type': 'object',
                'properties': self.parameters,
                'required': list(self.required),
                'additionalProperties': False,
            },
        }


def string(description: str, enum: list[str] | None = None) -> dict[str, Any]:
    spec: dict[str, Any] = {'type': 'string', 'description': description}
    if enum:
        spec['enum'] = enum
    return spec


def integer(description: str, minimum: int | None = None, maximum: int | None = None) -> dict[str, Any]:
    spec: dict[str, Any] = {'type': 'integer', 'description': description}
    if minimum is not None:
        spec['minimum'] = minimum
    if maximum is not None:
        spec['maximum'] = maximum
    return spec


def boolean(description: str) -> dict[str, Any]:
    return {'type': 'boolean', 'description': description}


def tool(
    name: str,
    description: str,
    parameters: dict[str, dict[str, Any]] | None = None,
    required: tuple[str, ...] = (),
    label: LabelFunc | None = None,
    command: LabelFunc | None = None,
    timeout: float | None = None,
) -> Callable[[ToolFunc], Tool]:
    def wrap(func: ToolFunc) -> Tool:
        return Tool(
            name=name,
            description=description,
            parameters=parameters or {},
            required=required,
            func=func,
            label=label or (lambda _: name),
            command=command or (lambda args: f'{name} {args}' if args else name),
            timeout=timeout,
        )
    return wrap


class Toolbox:
    def __init__(self, tools: list[Tool], timeout: float = 30.0) -> None:
        self._tools = {item.name: item for item in tools}
        if len(self._tools) != len(tools):
            raise ValueError('tool names must be unique')
        self._timeout = timeout

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def schemas(self) -> list[dict[str, Any]]:
        return [item.schema() for item in self._tools.values()]

    def _describe(self, name: str, arguments: dict[str, Any], attribute: str) -> str:
        item = self._tools.get(name)
        if item is None:
            return name
        try:
            return getattr(item, attribute)(arguments)
        except (KeyError, TypeError, ValueError):
            return name

    def label(self, name: str, arguments: dict[str, Any]) -> str:
        return self._describe(name, arguments, 'label')

    def command(self, name: str, arguments: dict[str, Any]) -> str:
        return self._describe(name, arguments, 'command')

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        item = self._tools.get(name)
        if item is None:
            return ToolResult(f'Unknown tool {name}.', is_error=True)
        limit = item.timeout or self._timeout
        try:
            result = await asyncio.wait_for(item.func(**arguments), limit)
        except ToolError as error:
            return ToolResult(str(error), is_error=True)
        except TimeoutError:
            return ToolResult(f'{name} timed out after {limit:.0f} seconds.', is_error=True)
        except TypeError as error:
            return ToolResult(f'Bad arguments for {name}: {error}', is_error=True)
        except Exception as error:
            log.exception('tool %s failed', name)
            return ToolResult(f'{name} failed: {type(error).__name__}: {error}', is_error=True)
        return result if isinstance(result, ToolResult) else ToolResult(result)
