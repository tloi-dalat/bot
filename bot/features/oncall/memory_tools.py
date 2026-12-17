import re
from datetime import datetime, timedelta, timezone

from bot.ai.tools import Tool, ToolError, integer, string, tool
from bot.core.redact import redact
from bot.features.oncall.context import current
from bot.services import Services
from bot.services.memory import Conversation, Incident, Note, Recall

INCIDENT_TEXT = {
    'symptoms': 'What people saw: alerts, errors, slow pages.',
    'cause': 'Root cause. Use what the human said if they stated it.',
    'fix': 'What fixed it.',
    'failed_attempts': 'What was tried and did not help.',
    'commands': 'Commands that diagnosed or fixed it, one per line.',
    'alertnames': 'Alert names involved, space-separated.',
    'namespaces': 'Namespaces involved, space-separated.',
}


def _day(moment: datetime | None) -> str:
    return f'{moment:%Y-%m-%d}' if moment else '?'


def format_incident(item: Incident, width: int = 600) -> str:
    head = f'incident #{item.id} ({_day(item.resolved_at)}): {item.title}'
    tags = ' '.join(filter(None, [item.alertnames, item.namespaces]))
    lines = [head + (f' [{tags}]' if tags else '')]
    for name in ('symptoms', 'cause', 'fix', 'failed_attempts', 'commands'):
        value = (getattr(item, name) or '').strip()
        if value:
            lines.append(f'  {name.replace("_", " ")}: {value[:width]}')
    if item.resolved_by_id:
        lines.append(f'  resolved by <@{item.resolved_by_id}>')
    if item.thread_url:
        lines.append(f'  thread: {item.thread_url}')
    return '\n'.join(lines)


def format_note(item: Note) -> str:
    meta = ', '.join(filter(None, [
        item.scope, f'by <@{item.author_id}>' if item.author_id else '', _day(item.created_at),
        f'until {_day(item.expires_at)}' if item.expires_at else '',
    ]))
    return f'note #{item.id} ({meta}): {item.text}'


def _short(text: str, width: int) -> str:
    text = ' '.join(text.split())
    return text if len(text) <= width else text[:width - 1] + '…'


def format_conversation(item: Conversation, width: int = 300) -> str:
    when = f'{item.created_at:%Y-%m-%d %H:%M} UTC' if item.created_at else '?'
    lines = [f'conversation #{item.id} ({when}, <@{item.user_id}>, {item.feature}): {_short(item.question, width)}']
    if item.answer:
        lines.append(f'  answer: {_short(item.answer, width)}')
    if item.thread_url:
        lines.append(f'  thread: {item.thread_url}')
    return '\n'.join(lines)


def user_id(value: str) -> int | None:
    digits = re.sub(r'\D', '', value or '')
    return int(digits) if digits else None


def format_recall(recall: Recall) -> str:
    blocks = [format_incident(item) for item in recall.incidents] + [format_note(item) for item in recall.notes]
    return '\n'.join(blocks)


def recall_label(recall: Recall) -> str:
    parts = [f'incident #{item.id}' for item in recall.incidents] + [f'note #{item.id}' for item in recall.notes]
    return ', '.join(parts)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as error:
        raise ToolError(f'Bad time {value!r}; use ISO 8601 like 2026-12-07T09:15:00Z.') from error
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def build_memory_tools(services: Services) -> list[Tool]:
    memory = services.memory
    incident_params = {name: string(description) for name, description in INCIDENT_TEXT.items()}

    @tool(
        'search_memory',
        'Search past incidents and saved notes by keywords (alert names, pods, errors, services).',
        {
            'query': string('Keywords to search for.'),
            'kind': string('What to search.', ['all', 'incident', 'note']),
        },
        ('query',),
        label=lambda args: 'memory search',
        command=lambda args: f'memory search: {args.get("query", "")}',
    )
    async def search_memory(query: str, kind: str = 'all') -> str:
        incidents = await memory.search_incidents(query, 5) if kind in ('all', 'incident') else []
        notes = await memory.search_notes(query, 8) if kind in ('all', 'note') else []
        text = format_recall(Recall(incidents, notes))
        return text or 'Nothing in memory matches.'

    @tool(
        'past_conversations',
        'Questions people asked you before and your answers, newest first or best match for a query. Use it when '
        'someone asks what they or others asked earlier, or whether something was discussed before.',
        {
            'query': string('Keywords to match. Leave empty for the most recent.'),
            'user': string('Only this person, as <@id> or the numeric id. Leave empty for everyone.'),
            'days': integer('How far back to look (default 7).', 1, 365),
            'limit': integer('How many (default 10).', 1, 20),
        },
        (),
        label=lambda args: 'past conversations',
        command=lambda args: f'memory conversations: {args.get("query") or "recent"} {args.get("user") or ""}'.strip(),
    )
    async def past_conversations(query: str = '', user: str = '', days: int = 7, limit: int = 10) -> str:
        items = await memory.conversations(query, user_id(user), days, limit)
        return '\n'.join(format_conversation(item) for item in items) or 'No matching conversations.'

    @tool(
        'save_incident',
        'Save a resolved incident to memory. Call it when a human says the problem is resolved or fixed, with '
        'what this conversation established. Keep every field short and factual.',
        {'title': string('One-line summary, e.g. "Celery stopped consuming after a Redis restart".'),
         **incident_params,
         'started_at': string('When it started, ISO 8601 UTC, if known.')},
        ('title', 'cause', 'fix'),
        label=lambda args: 'save incident',
        command=lambda args: f'memory save incident: {args.get("title", "")}',
    )
    async def save_incident(title: str, started_at: str | None = None, **fields: str) -> str:
        request = current.get()
        item = await memory.save_incident(Incident(
            title=redact(title),
            started_at=_parse_time(started_at),
            resolved_by_id=request.author_id,
            thread_url=request.thread_url or request.message_url,
            **{name: redact(value) for name, value in fields.items() if name in INCIDENT_TEXT},
        ))
        return f'Saved as incident #{item.id}.'

    @tool(
        'update_incident',
        'Correct a saved incident, e.g. when a human says the cause of #12 was something else.',
        {'id': integer('Incident number.', 1), 'title': string('New one-line summary.'), **incident_params},
        ('id',),
        label=lambda args: f'update incident #{args.get("id")}',
        command=lambda args: f'memory update incident #{args.get("id")}',
    )
    async def update_incident(id: int, **fields: str) -> str:
        item = await memory.update_incident(id, {name: redact(value) for name, value in fields.items()})
        return f'Updated:\n{format_incident(item)}'

    @tool(
        'remember',
        'Save a lasting fact as a note: a decision, a temporary situation (set expires_in_days), what normal '
        'looks like, or a preference. Never save status snapshots, metrics that change, or secrets.',
        {
            'text': string('The fact, one or two sentences.'),
            'scope': string('What it is about, e.g. "online-judge celery" or "production".'),
            'expires_in_days': integer('Forget it after this many days, for temporary situations.', 1, 365),
        },
        ('text',),
        label=lambda args: 'remember',
        command=lambda args: f'memory remember: {args.get("text", "")[:80]}',
    )
    async def remember(text: str, scope: str = '', expires_in_days: int | None = None) -> str:
        request = current.get()
        expires = datetime.now(timezone.utc) + timedelta(days=expires_in_days) if expires_in_days else None
        item = await memory.add_note(Note(
            text=redact(text), scope=redact(scope), author_id=request.author_id,
            source_url=request.message_url, expires_at=expires,
        ))
        return f'Saved as note #{item.id}' + (f', until {expires:%Y-%m-%d}.' if expires else '.')

    @tool(
        'forget',
        'Delete an incident, note or logged conversation from memory when a human asks to forget it or it is wrong.',
        {'kind': string('What to delete.', ['incident', 'note', 'conversation']), 'id': integer('Its number.', 1)},
        ('kind', 'id'),
        label=lambda args: f'forget {args.get("kind")} #{args.get("id")}',
        command=lambda args: f'memory forget {args.get("kind")} #{args.get("id")}',
    )
    async def forget(kind: str, id: int) -> str:
        if not await memory.delete(kind, id):
            raise ToolError(f'No {kind} #{id}.')
        return f'Forgot {kind} #{id}.'

    return [search_memory, past_conversations, save_incident, update_incident, remember, forget]
