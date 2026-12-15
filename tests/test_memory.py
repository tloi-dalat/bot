import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from bot.ai.tools import Toolbox
from bot.features.oncall.context import Request, current
from bot.features.oncall.memory_tools import build_memory_tools, format_recall, recall_label
from bot.services.memory import Incident, Memory, Note, Recall, conninfo, tsquery


def test_tsquery():
    assert tsquery('Celery stuck after Redis restart, celery!') == 'celery:* | stuck:* | after:* | redis:* | restart:*'
    assert tsquery('a ! ?') == ''
    injection = 'x' + chr(39) + '); drop table memory_note; --'
    assert tsquery(injection) == 'drop:* | table:* | memory_note:*'


def test_format_recall():
    moment = datetime(2026, 12, 7, tzinfo=timezone.utc)
    recall = Recall(
        [Incident(title='Celery stuck', cause='Redis restart', fix='rollout restart', id=12, resolved_at=moment,
                  alertnames='CeleryQueue', thread_url='https://discord/x')],
        [Note(text='Judges scaled down for the contest', scope='online-judge', author_id=7, id=3,
              created_at=moment, expires_at=moment + timedelta(days=3))],
    )
    text = format_recall(recall)
    assert 'incident #12 (2026-12-07): Celery stuck [CeleryQueue]' in text
    assert '  cause: Redis restart' in text and 'thread: https://discord/x' in text
    assert 'note #3 (online-judge, by <@7>, 2026-12-07, until 2026-12-10): Judges scaled down' in text
    assert recall_label(recall) == 'incident #12, note #3'


def database() -> str:
    return conninfo(
        os.environ.get('DATABASE_HOST', ''), int(os.environ.get('DATABASE_PORT', '5432')),
        os.environ.get('DATABASE_NAME', 'bot'), os.environ.get('DATABASE_USER', 'bot'),
        os.environ.get('DATABASE_PASSWORD', ''), os.environ.get('DATABASE_SSLMODE', 'prefer'),
    )


@pytest.fixture
async def memory():
    if not os.environ.get('DATABASE_HOST'):
        pytest.skip('no test database (start compose.test.yaml and load .env.example)')
    store = Memory(database())
    try:
        await store._fetch('TRUNCATE memory_incident, memory_note RESTART IDENTITY')
    except Exception as error:
        await store.close()
        pytest.skip(f'memory tables missing, apply schema/ with atlas first: {error}')
    yield store
    await store.close()


async def test_incident_roundtrip(memory):
    saved = await memory.save_incident(Incident(
        title='Celery stopped consuming after a Redis restart', alertnames='CeleryQueueGrowing',
        namespaces='online-judge', cause='Celery lost its Redis connection', fix='rollout restart deploy/celery',
    ))
    await memory.save_incident(Incident(title='Disk almost full on chall', cause='old images', fix='prune'))
    assert saved.id == 1 and saved.resolved_at is not None
    found = await memory.search_incidents('celery queue growing in online-judge')
    assert [item.id for item in found] == [1]
    updated = await memory.update_incident(1, {'cause': 'Redis restart broke the consumer', 'resolved_by_id': 9})
    assert updated.cause == 'Redis restart broke the consumer' and updated.resolved_by_id is None
    assert [item.id for item in await memory.search_incidents('consumer')] == [1]
    assert await memory.delete('incident', 1) and not await memory.delete('incident', 1)


async def test_notes_expire(memory):
    now = datetime.now(timezone.utc)
    await memory.add_note(Note(text='Five judges are scaled down for the contest', scope='online-judge',
                               expires_at=now + timedelta(days=2)))
    await memory.add_note(Note(text='Old judge note', scope='online-judge', expires_at=now - timedelta(days=1)))
    await memory.add_note(Note(text='Give times in ICT', scope='preferences'))
    assert [n.text for n in await memory.search_notes('judges')] == ['Five judges are scaled down for the contest']
    assert len(await memory.search_notes('')) == 2


async def test_memory_tools(memory):
    services = SimpleNamespace(memory=memory)
    box = Toolbox(build_memory_tools(services))
    token = current.set(Request(author_id=7, message_url='https://discord/m/1', thread_url='https://discord/t/1'))
    try:
        saved = await box.call('save_incident', {
            'title': 'Site OOM killed', 'cause': 'memory limit too low, password=hunter2', 'fix': 'raised limit',
            'alertnames': 'ContainerOOMKilled',
        })
        assert saved.text == 'Saved as incident #1.'
        note = await box.call('remember', {'text': 'Contest on Sunday', 'expires_in_days': 3})
        assert note.text.startswith('Saved as note #1, until ')
        found = await box.call('search_memory', {'query': 'OOM killed contest'})
        assert 'incident #1' in found.text and 'note #1' in found.text and 'hunter2' not in found.text
        assert 'resolved by <@7>' in found.text and 'https://discord/t/1' in found.text
        missing = await box.call('forget', {'kind': 'note', 'id': 99})
        assert missing.is_error
        assert (await box.call('forget', {'kind': 'note', 'id': 1})).text == 'Forgot note #1.'
    finally:
        current.reset(token)


async def test_disabled_memory():
    box = Toolbox(build_memory_tools(SimpleNamespace(memory=Memory(''))))
    result = await box.call('search_memory', {'query': 'x'})
    assert result.is_error and 'not configured' in result.text
