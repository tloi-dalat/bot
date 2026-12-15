from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from bot.ai.agent import AgentResult
from bot.ai.tools import ToolResult
from bot.core.parts import Artifact, TextPart, Turn
from bot.core.reply import Reply, deliver
from bot.core.status import StatusLine
from bot.features.oncall.handler import OncallHandler, WORKING, recall_query
from bot.services.memory import Incident, Recall
from tests.test_oncall_tools import settings


class RecordingAgent:
    async def run(self, system, turns, toolbox, max_tool_calls, observer):
        self.turns = turns
        return AgentResult('Fine.', [], ['pods online-judge'])


class FakeAgent:
    async def run(self, system, turns, toolbox, max_tool_calls, observer):
        await observer.block_started('thinking')
        await observer.thinking('Check pods.')
        await observer.tool_started('t1', 'pods online-judge', 'kubectl -n online-judge get pods')
        await observer.tool_finished('t1', ToolResult('site-1 Running'))
        return AgentResult('All pods are fine.', [Artifact('chart.png', b'png')], ['pods online-judge'])


def placeholder_message():
    placeholder = MagicMock(spec=discord.Message)
    placeholder.content = WORKING
    placeholder.edit = AsyncMock()
    placeholder.reply = AsyncMock()
    return placeholder


class FakeMemory:
    enabled = True

    def __init__(self):
        self.queries, self.logged = [], []

    async def log_conversation(self, conversation, retention_days):
        self.logged.append((conversation, retention_days))

    async def recall(self, text):
        self.queries.append(text)
        return Recall([Incident(title='Judge queue stuck', cause='bridge down', id=7)], [])


def make_message(placeholder):
    me = SimpleNamespace(id=1, display_name='oncall', bot=True)
    message = MagicMock(spec=discord.Message)
    message.id = 5
    message.content = '<@1> is the judge ok?'
    message.author = SimpleNamespace(id=7, display_name='quan', bot=False)
    message.webhook_id = None
    message.attachments = []
    message.reference = None
    message.guild = SimpleNamespace(me=me)
    message.channel = MagicMock(spec=discord.TextChannel)
    message.reply = AsyncMock(return_value=placeholder)
    return message, me


async def test_handler_recalls_memory():
    memory = FakeMemory()
    agent = RecordingAgent()
    placeholder = placeholder_message()
    placeholder.create_thread = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=403), 'no'))
    message, me = make_message(placeholder)
    services = SimpleNamespace(agent=agent, repos=SimpleNamespace(enabled=False, repos={}), memory=memory)
    bot = SimpleNamespace(settings=settings(), services=services, user=me)
    await OncallHandler(bot).handle(message)
    assert 'is the judge ok?' in memory.queries[0]
    texts = [part.text for part in agent.turns[-1].parts]
    assert texts[1].startswith('From memory') and 'incident #7' in texts[1]
    assert placeholder.edit.await_args.kwargs['content'].endswith('-# checked: pods online-judge · memory: incident #7')
    conversation, days = memory.logged[0]
    assert (conversation.feature, conversation.user_id, conversation.question, conversation.answer, days) == (
        'oncall', 7, 'is the judge ok?', 'Fine.', 90,
    )


async def test_handler_streams_to_thread_and_edits_answer():
    thread = MagicMock()
    thread.send = AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))
    placeholder = placeholder_message()
    placeholder.create_thread = AsyncMock(return_value=thread)
    me = SimpleNamespace(id=1, display_name='oncall', bot=True)
    message = MagicMock(spec=discord.Message)
    message.id = 5
    message.content = '<@1> is the judge ok?'
    message.author = SimpleNamespace(id=7, display_name='quan', bot=False)
    message.webhook_id = None
    message.attachments = []
    message.reference = None
    message.guild = SimpleNamespace(me=me)
    message.channel = MagicMock(spec=discord.TextChannel)
    message.reply = AsyncMock(return_value=placeholder)
    services = SimpleNamespace(
        agent=FakeAgent(), kube=None, prometheus=None, alertmanager=None,
        repos=SimpleNamespace(enabled=False, repos={}), memory=SimpleNamespace(enabled=False),
    )
    bot = SimpleNamespace(settings=settings(), services=services, user=me)

    await OncallHandler(bot).handle(message)

    assert placeholder.create_thread.await_args.kwargs['name'] == 'quan: is the judge ok?'
    log = thread.send.await_args_list[0].args[0]
    assert '> Check pods.' in log and '$ kubectl -n online-judge get pods' in log
    final = placeholder.edit.await_args.kwargs
    assert final['content'] == 'All pods are fine.\n-# checked: pods online-judge'
    assert [file.filename for file in final['attachments']] == ['chart.png']


async def test_deliver_long_answer_attaches_file():
    placeholder = placeholder_message()
    await deliver(placeholder, Reply('word ' * 3000, footer='checked: x'))
    kwargs = placeholder.edit.await_args.kwargs
    assert kwargs['content'].endswith('-# checked: x')
    assert [file.filename for file in kwargs['attachments']] == ['answer.md']


def test_recall_query_uses_message_text_only():
    turns = [
        Turn('user', [TextPart('(Now: 2026-12-15 10:00 UTC, 17:00 ICT.)'), TextPart('quan (<@7>): celery stuck')],
             'celery stuck'),
        Turn('assistant', [TextPart('Restart it.')]),
        Turn('user', [TextPart('quan (<@7>): still stuck')], 'still stuck'),
    ]
    assert recall_query(turns) == 'celery stuck\nstill stuck'


async def test_approval_goes_to_the_channel_when_there_is_a_thread(monkeypatch):
    calls = []

    async def fake_ask_on(message, restore, policy, text):
        calls.append((message, restore, text, status._lock.locked()))
        return False, 'anh'

    monkeypatch.setattr('bot.core.approval.ask_on', fake_ask_on)
    services = SimpleNamespace(repos=SimpleNamespace(enabled=False, repos={}), memory=SimpleNamespace(enabled=False))
    handler = OncallHandler(SimpleNamespace(settings=settings(), services=services))
    live = SimpleNamespace(notes=[])

    async def note(text):
        live.notes.append(text)

    live.note = note
    placeholder = SimpleNamespace(content=WORKING)
    status = StatusLine(placeholder, lambda: '-# $ kubectl get pods · 1 check · 0:05')
    assert await handler._approve('Run?', live, status) == (False, 'anh')
    assert calls == [(placeholder, '-# $ kubectl get pods · 1 check · 0:05', 'Run?', True)]
    assert live.notes == ['🔐 waiting for approval in the channel', '❌ denied by anh']
    assert status.shown == '' and not status._lock.locked()
