import logging
import re
from dataclasses import dataclass, field, fields
from datetime import datetime
from typing import Any

from psycopg import errors, sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from bot.ai.tools import ToolError

log = logging.getLogger(__name__)

WORD = re.compile(r'\w+', re.UNICODE)
MAX_FIELD = 4000
MAX_TERMS = 16


@dataclass
class Incident:
    title: str
    alertnames: str = ''
    namespaces: str = ''
    symptoms: str = ''
    cause: str = ''
    fix: str = ''
    failed_attempts: str = ''
    commands: str = ''
    resolved_by_id: int | None = None
    thread_url: str = ''
    started_at: datetime | None = None
    id: int | None = None
    resolved_at: datetime | None = None


@dataclass
class Note:
    text: str
    scope: str = ''
    author_id: int | None = None
    source_url: str = ''
    expires_at: datetime | None = None
    id: int | None = None
    created_at: datetime | None = None


@dataclass
class Conversation:
    feature: str
    user_id: int
    question: str
    answer: str = ''
    channel_id: int | None = None
    message_url: str = ''
    thread_url: str = ''
    id: int | None = None
    created_at: datetime | None = None


@dataclass
class Recall:
    incidents: list[Incident] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)


INCIDENT_FIELDS = [f.name for f in fields(Incident) if f.name not in ('id', 'resolved_at')]
EDITABLE_INCIDENT_FIELDS = tuple(name for name in INCIDENT_FIELDS if name not in ('resolved_by_id', 'thread_url'))


def tsquery(text: str) -> str:
    terms: list[str] = []
    for word in WORD.findall(text.lower()):
        if len(word) > 1 and word not in terms:
            terms.append(word)
    return ' | '.join(f'{term}:*' for term in terms[:MAX_TERMS])


def _clip(value: Any) -> Any:
    return value[:MAX_FIELD] if isinstance(value, str) else value


class Memory:
    def __init__(self, conninfo: str) -> None:
        self.enabled = bool(conninfo)
        self.pool = AsyncConnectionPool(
            conninfo, min_size=0, max_size=4, open=False, timeout=10,
            kwargs={'row_factory': dict_row, 'autocommit': True},
        ) if conninfo else None
        self._opened = False

    async def _connection(self) -> Any:
        if self.pool is None:
            raise ToolError('Memory is not configured (no database).')
        if not self._opened:
            await self.pool.open(wait=False)
            self._opened = True
        return self.pool.connection()

    async def _fetch(self, query: Any, params: Any = None) -> list[dict[str, Any]]:
        try:
            async with await self._connection() as connection:
                cursor = await connection.execute(query, params)
                return await cursor.fetchall() if cursor.description else []
        except ToolError:
            raise
        except errors.Error as error:
            log.warning('memory query failed', exc_info=True)
            raise ToolError(f'Memory database error: {error.__class__.__name__}: {error}') from error
        except Exception as error:
            raise ToolError(f'Memory database is not reachable: {error}') from error

    async def close(self) -> None:
        if self.pool is not None and self._opened:
            await self.pool.close()

    async def save_incident(self, incident: Incident) -> Incident:
        values = {name: _clip(getattr(incident, name)) for name in INCIDENT_FIELDS}
        query = sql.SQL('INSERT INTO memory_incident ({}) VALUES ({}) RETURNING id, resolved_at').format(
            sql.SQL(', ').join(map(sql.Identifier, values)),
            sql.SQL(', ').join(map(sql.Placeholder, values)),
        )
        row = (await self._fetch(query, values))[0]
        incident.id, incident.resolved_at = row['id'], row['resolved_at']
        return incident

    async def update_incident(self, incident_id: int, changes: dict[str, Any]) -> Incident:
        changes = {key: _clip(value) for key, value in changes.items() if key in EDITABLE_INCIDENT_FIELDS}
        if not changes:
            raise ToolError(f'Nothing to change. Editable fields: {", ".join(EDITABLE_INCIDENT_FIELDS)}.')
        query = sql.SQL('UPDATE memory_incident SET {}, updated_at = now() WHERE id = {} RETURNING *').format(
            sql.SQL(', ').join(
                sql.SQL('{} = {}').format(sql.Identifier(key), sql.Placeholder(key)) for key in changes
            ),
            sql.Placeholder('id'),
        )
        rows = await self._fetch(query, {**changes, 'id': incident_id})
        if not rows:
            raise ToolError(f'No incident #{incident_id}.')
        return _incident(rows[0])

    async def add_note(self, note: Note) -> Note:
        rows = await self._fetch(
            'INSERT INTO memory_note (text, scope, author_id, source_url, expires_at) '
            'VALUES (%(text)s, %(scope)s, %(author_id)s, %(source_url)s, %(expires_at)s) RETURNING id, created_at',
            {
                'text': _clip(note.text), 'scope': _clip(note.scope), 'author_id': note.author_id,
                'source_url': note.source_url, 'expires_at': note.expires_at,
            },
        )
        note.id, note.created_at = rows[0]['id'], rows[0]['created_at']
        return note

    async def delete(self, kind: str, item_id: int) -> bool:
        table = {'incident': 'memory_incident', 'note': 'memory_note', 'conversation': 'memory_conversation'}.get(kind)
        if table is None:
            raise ToolError('kind must be incident, note or conversation.')
        rows = await self._fetch(
            sql.SQL('DELETE FROM {} WHERE id = %s RETURNING id').format(sql.Identifier(table)), (item_id,),
        )
        return bool(rows)

    async def search_incidents(self, text: str, limit: int = 3) -> list[Incident]:
        query = tsquery(text)
        if not query:
            rows = await self._fetch('SELECT * FROM memory_incident ORDER BY resolved_at DESC LIMIT %s', (limit,))
        else:
            rows = await self._fetch(
                "SELECT *, ts_rank(search, to_tsquery('simple', %(q)s)) AS rank FROM memory_incident "
                "WHERE search @@ to_tsquery('simple', %(q)s) ORDER BY rank DESC, resolved_at DESC LIMIT %(limit)s",
                {'q': query, 'limit': limit},
            )
        return [_incident(row) for row in rows]

    async def search_notes(self, text: str, limit: int = 5) -> list[Note]:
        query = tsquery(text)
        active = '(expires_at IS NULL OR expires_at > now())'
        if not query:
            rows = await self._fetch(
                f'SELECT * FROM memory_note WHERE {active} ORDER BY created_at DESC LIMIT %s', (limit,),
            )
        else:
            rows = await self._fetch(
                f"SELECT *, ts_rank(search, to_tsquery('simple', %(q)s)) AS rank FROM memory_note "
                f"WHERE {active} AND search @@ to_tsquery('simple', %(q)s) "
                'ORDER BY rank DESC, created_at DESC LIMIT %(limit)s',
                {'q': query, 'limit': limit},
            )
        return [_note(row) for row in rows]

    async def log_conversation(self, conversation: Conversation, retention_days: int) -> Conversation:
        rows = await self._fetch(
            'INSERT INTO memory_conversation '
            '(feature, user_id, channel_id, message_url, thread_url, question, answer) VALUES '
            '(%(feature)s, %(user_id)s, %(channel_id)s, %(message_url)s, %(thread_url)s, %(question)s, %(answer)s) '
            'RETURNING id, created_at',
            {
                'feature': conversation.feature, 'user_id': conversation.user_id,
                'channel_id': conversation.channel_id, 'message_url': conversation.message_url,
                'thread_url': conversation.thread_url, 'question': _clip(conversation.question),
                'answer': _clip(conversation.answer),
            },
        )
        conversation.id, conversation.created_at = rows[0]['id'], rows[0]['created_at']
        await self._fetch(
            'DELETE FROM memory_conversation WHERE created_at < now() - make_interval(days => %s)',
            (retention_days,),
        )
        return conversation

    async def conversations(
        self, text: str = '', user_id: int | None = None, days: int = 7, limit: int = 10,
    ) -> list[Conversation]:
        query = tsquery(text)
        filters = ['created_at > now() - make_interval(days => %(days)s)']
        if user_id is not None:
            filters.append('user_id = %(user_id)s')
        where = ' AND '.join(filters)
        params = {'q': query, 'user_id': user_id, 'days': days, 'limit': limit}
        if query:
            rows = await self._fetch(
                f"SELECT *, ts_rank(search, to_tsquery('simple', %(q)s)) AS rank FROM memory_conversation "
                f"WHERE {where} AND search @@ to_tsquery('simple', %(q)s) "
                'ORDER BY rank DESC, created_at DESC LIMIT %(limit)s',
                params,
            )
        else:
            rows = await self._fetch(
                f'SELECT * FROM memory_conversation WHERE {where} ORDER BY created_at DESC LIMIT %(limit)s', params,
            )
        return [_conversation(row) for row in rows]

    async def recall(self, text: str) -> Recall:
        return Recall(await self.search_incidents(text), await self.search_notes(text))


def _incident(row: dict[str, Any]) -> Incident:
    return Incident(**{f.name: row.get(f.name) for f in fields(Incident) if f.name in row})


def _note(row: dict[str, Any]) -> Note:
    return Note(**{f.name: row.get(f.name) for f in fields(Note) if f.name in row})


def _conversation(row: dict[str, Any]) -> Conversation:
    return Conversation(**{f.name: row.get(f.name) for f in fields(Conversation) if f.name in row})


def conninfo(host: str, port: int, name: str, user: str, password: str, sslmode: str) -> str:
    if not host:
        return ''
    return make_conninfo(host=host, port=port, dbname=name, user=user, password=password, sslmode=sslmode)
