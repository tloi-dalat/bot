import asyncio
from types import SimpleNamespace

from bot.ai.agent import Agent
from bot.ai.tools import ToolError, ToolResult, Toolbox, integer, string, tool
from bot.core.parts import Artifact, TextPart, Turn


def block(**kwargs):
    return SimpleNamespace(**kwargs)


def response(content, stop_reason):
    usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=stop_reason, usage=usage, model='test')


class FakeStream:
    def __init__(self, final):
        self.final = final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self._events()

    async def _events(self):
        for item in self.final.content:
            yield SimpleNamespace(type='content_block_start', content_block=SimpleNamespace(type=item.type))
            if item.type == 'thinking':
                yield SimpleNamespace(type='content_block_delta', delta=SimpleNamespace(
                    type='thinking_delta', thinking=item.thinking))
            if item.type == 'text':
                delta = SimpleNamespace(type='text_delta', text=item.text)
                yield SimpleNamespace(type='content_block_delta', delta=delta)

    async def get_final_message(self):
        return self.final


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        return FakeStream(self.responses.pop(0))


class Recorder:
    def __init__(self):
        self.events = []

    async def block_started(self, kind):
        self.events.append(('start', kind))

    async def thinking(self, delta):
        self.events.append(('thinking', delta))

    async def text(self, delta):
        self.events.append(('text', delta))

    async def tool_started(self, call_id, label, command):
        self.events.append(('tool', label, command))

    async def tool_finished(self, call_id, result):
        self.events.append(('done', result.text))


def fake_client(responses):
    messages = FakeMessages(responses)
    return SimpleNamespace(messages=messages), messages


@tool(
    'echo', 'Echo text.', {'text': string('Text.')}, ('text',),
    label=lambda args: f'echo {args["text"]}', command=lambda args: f'echo {args["text"]}',
)
async def echo(text):
    return ToolResult(text.upper(), artifacts=[Artifact('echo.txt', text.encode())])


@tool('fail', 'Always fails.')
async def fail():
    raise ToolError('nope')


@tool('slow', 'Sleeps.', {'seconds': integer('Seconds.')})
async def slow(seconds=5):
    await asyncio.sleep(seconds)
    return 'done'


async def test_agent_runs_tools_and_collects_artifacts():
    client, messages = fake_client([
        response([
            block(type='thinking', thinking='Check echo.', signature='sig'),
            block(type='tool_use', id='t1', name='echo', input={'text': 'hi'}),
        ], 'tool_use'),
        response([block(type='text', text='All good.')], 'end_turn'),
    ])
    agent = Agent(client, 'model', 100, thinking={'type': 'adaptive', 'display': 'summarized'})
    recorder = Recorder()
    result = await agent.run('system', [Turn('user', [TextPart('check')])], Toolbox([echo]), 5, recorder)
    assert recorder.events == [
        ('start', 'thinking'), ('thinking', 'Check echo.'), ('tool', 'echo hi', 'echo hi'), ('done', 'HI'),
        ('start', 'text'), ('text', 'All good.'),
    ]
    assert messages.calls[0]['thinking'] == {'type': 'adaptive', 'display': 'summarized'}
    thinking = {'type': 'thinking', 'thinking': 'Check echo.', 'signature': 'sig'}
    assert messages.calls[1]['messages'][1]['content'][0] == thinking
    assert result.text == 'All good.'
    assert result.footer() == 'checked: echo hi'
    assert [a.filename for a in result.artifacts] == ['echo.txt']
    tool_result = messages.calls[1]['messages'][-2]['content'][0]
    assert tool_result['type'] == 'tool_result'
    assert tool_result['content'][0]['text'] == 'HI'


async def test_agent_stops_tools_at_limit():
    client, messages = fake_client([
        response([
            block(type='tool_use', id='t1', name='echo', input={'text': 'a'}),
            block(type='tool_use', id='t2', name='echo', input={'text': 'b'}),
        ], 'tool_use'),
        response([block(type='text', text='Partial.')], 'end_turn'),
    ])
    agent = Agent(client, 'model', 100)
    result = await agent.run('system', [Turn('user', [TextPart('check')])], Toolbox([echo]), 1)
    assert result.checks == ['echo a']
    content = messages.calls[1]['messages'][-2]['content']
    assert content[1]['is_error'] is True
    assert content[-1]['type'] == 'text'
    assert messages.calls[1]['tool_choice'] == {'type': 'none'}


async def test_toolbox_errors():
    box = Toolbox([fail, slow], timeout=0.05)
    assert (await box.call('fail', {})).is_error
    assert 'timed out' in (await box.call('slow', {'seconds': 1})).text
    assert 'Bad arguments' in (await box.call('slow', {'nope': 1})).text
    assert 'Unknown tool' in (await box.call('missing', {})).text
