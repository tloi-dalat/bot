from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass

Approver = Callable[[str], Awaitable[tuple[bool, str]]]


@dataclass(frozen=True)
class Request:
    author_id: int | None = None
    message_url: str = ''
    thread_url: str = ''
    approve: Approver | None = None


current = ContextVar('oncall_request', default=Request())
