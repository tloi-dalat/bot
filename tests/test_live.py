from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.core.live import LiveLog, preview
from bot.core.parts import Artifact
from bot.core.reply import MESSAGE_LIMIT
from bot.core.status import StatusLine


class FakeMessage:
    def __init__(self, content):
        self.content = content
        self.edits = []

    async def edit(self, content):
        self.content = content
        self.edits.append(content)


class FakeThread:
    def __init__(self):
        self.messages = []

    async def send(self, content, **kwargs):
        message = FakeMessage(content)
        self.messages.append(message)
        return message


def test_preview_keeps_last_lines():
    text = '\n'.join(f'line {i}' for i in range(20)) + '\n' + 'x' * 300
    out = preview(text, lines=3, width=50)
    assert out.splitlines()[0] == '… 18 more lines'
    assert out.splitlines()[-1].endswith('…') and len(out.splitlines()[-1]) == 50


async def test_live_log_streams_and_edits():
    thread = FakeThread()
    live = LiveLog(thread)
    await live.block_started('thinking')
    await live.thinking('Look at ')
    await live.thinking('celery first.')
    await live.tool_started('t1', 'logs online-judge/celery', 'kubectl -n online-judge logs celery --tail=100')
    await live.flush()
    assert len(thread.messages) == 1
    first = thread.messages[0].content
    assert '> Look at celery first.' in first and '⏳ **logs online-judge/celery**' in first
    result = SimpleNamespace(text='worker ready\n```oops', is_error=False, artifacts=[Artifact('a.log', b'')])
    await live.tool_finished('t1', result)
    await live.close('✅ done')
    content = thread.messages[0].content
    assert '✅ **logs online-judge/celery**' in content
    assert '$ kubectl -n online-judge logs celery --tail=100' in content
    assert content.count('```') % 2 == 0
    assert '-# 📎 a.log' in content and '-# ✅ done' in content


async def test_live_log_rolls_over_messages():
    thread = FakeThread()
    live = LiveLog(thread)
    for index in range(30):
        await live.tool_started(f't{index}', f'check {index}', 'x' * 100)
    await live.flush()
    assert len(thread.messages) > 1
    assert all(len(message.content) <= MESSAGE_LIMIT for message in thread.messages)


async def test_live_log_tail_mode_uses_one_message():
    placeholder = FakeMessage('-# working')
    live = LiveLog(FakeThread(), first=placeholder, tail=True)
    for index in range(30):
        await live.tool_started(f't{index}', f'check {index}', 'x' * 100)
    await live.flush()
    assert len(placeholder.content) <= MESSAGE_LIMIT
    assert 'check 29' in placeholder.content
    assert placeholder.content.count('```') % 2 == 0


async def test_status_line_follows_the_latest_step(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr('bot.core.live.time.monotonic', lambda: clock[0])
    live = LiveLog(SimpleNamespace())
    assert live.status_line() == '-# 🔎 Looking into it… · 0 checks · 0:00'
    await live.thinking('Checking the listener. Then the')
    assert live.status() == '💭 Checking the listener.'
    await live.tool_started('1', 'listener logs', 'kubectl -n platform logs\n  deploy/x --tail=80')
    clock[0] = 165.0
    assert live.status_line() == '-# $ kubectl -n platform logs deploy/x --tail=80 · 1 check · 1:05'
    await live.tool_finished('1', SimpleNamespace(text='ok', is_error=True, artifacts=[]))
    await live.note('memory: note #1')
    assert live.status() == '⚠️ listener logs'
    await live.thinking('Hmm')
    assert live.status() == '💭 Thinking…'
    await live.text('The runner')
    assert live.status() == '✍️ Writing the answer…'
    await live.thinking('x' * 300 + '.')
    assert len(live.status()) == 120 and live.status().endswith('…')


async def test_status_line_edits_only_when_useful(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr('bot.core.status.time.monotonic', lambda: clock[0])
    message = SimpleNamespace(content='-# 🔎 Looking', edit=AsyncMock())
    lines = ['-# $ kubectl get pods · 1 check · 0:01']
    status = StatusLine(message, lambda: lines[0])
    await status.update()
    assert message.edit.await_count == 1
    lines[0] = '-# $ kubectl get pods · 1 check · 0:03'
    clock[0] = 2
    await status.update()
    assert message.edit.await_count == 1
    clock[0] = 6
    await status.update()
    assert message.edit.await_count == 2
    lines[0] = '-# 💭 Done. password=hunter2 · 1 check · 0:07'
    await status.update()
    assert message.edit.await_count == 3 and 'hunter2' not in message.edit.await_args.kwargs['content']
