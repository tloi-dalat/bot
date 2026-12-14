from types import SimpleNamespace

import pytest
from anthropic.types import Message

from bot.ai.tools import ToolError, Toolbox
from bot.features.oncall.context import Request, current
from bot.features.oncall.web_tools import build_web_tools
from bot.services import permissions
from bot.services.websearch import SearchResult, Source, WebSearch, search_tool
from tests.test_oncall_tools import settings

RULES = """
command:
  allow:
    - kubectl get *
web:
  allow:
    - https://Kubernetes.io/
    - docs.k3s.io
    - docs.k3s.io
  deny:
    - pinterest.com
"""


def message(content, stop_reason='end_turn', searches=1):
    return Message.model_validate({
        'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': 'm', 'content': content,
        'stop_reason': stop_reason, 'stop_sequence': None,
        'usage': {
            'input_tokens': 1, 'output_tokens': 1,
            'server_tool_use': {'web_search_requests': searches, 'web_fetch_requests': 0},
        },
    })


SEARCH = {'type': 'server_tool_use', 'id': 'srvtoolu_1', 'name': 'web_search', 'input': {'query': 'flannel mtu'}}
RESULTS = {
    'type': 'web_search_tool_result', 'tool_use_id': 'srvtoolu_1',
    'content': [
        {'type': 'web_search_result', 'url': 'https://docs.k3s.io/networking', 'title': 'Networking',
         'encrypted_content': 'abc', 'page_age': None},
    ],
}
ANSWER = {
    'type': 'text', 'text': 'host-gw needs MTU 1500.',
    'citations': [{'type': 'web_search_result_location', 'url': 'https://kubernetes.io/mtu', 'title': 'MTU',
                   'encrypted_index': 'x', 'cited_text': 'mtu'}],
}


class FakeMessages:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def test_load_web_rules(tmp_path):
    path = tmp_path / 'permissions.yaml'
    path.write_text(RULES)
    loaded = permissions.load(str(path))
    assert loaded.web.allow == ('kubernetes.io', 'docs.k3s.io')
    assert loaded.web.deny == ('pinterest.com',)
    assert loaded.command == permissions.Rules(('kubectl get *',), ())
    assert permissions.load(str(tmp_path / 'missing.yaml')) == permissions.Permissions()


def test_search_tool_spec():
    assert search_tool(3, ('a.io',), ('b.io',)) == {
        'type': 'web_search_20250305', 'name': 'web_search', 'max_uses': 3, 'allowed_domains': ['a.io'],
    }
    assert search_tool(3, (), ('b.io',))['blocked_domains'] == ['b.io']
    assert 'blocked_domains' not in search_tool(3, (), ())


async def test_web_search_collects_sources_and_continues():
    messages = FakeMessages([message([SEARCH, RESULTS], 'pause_turn'), message([ANSWER], searches=0)])
    web = WebSearch(SimpleNamespace(messages=messages), 'm')
    result = await web.search('flannel mtu', allowed=('docs.k3s.io',))
    assert result.text == 'host-gw needs MTU 1500.'
    assert result.sources == [
        Source('https://docs.k3s.io/networking', 'Networking'), Source('https://kubernetes.io/mtu', 'MTU'),
    ]
    assert result.searches == 1 and result.errors == []
    first, second = messages.calls
    assert first['tools'][0]['allowed_domains'] == ['docs.k3s.io']
    assert second['messages'][1]['role'] == 'assistant'
    assert second['messages'][1]['content'][1]['content'][0]['encrypted_content'] == 'abc'


async def test_web_search_reports_errors():
    error = {'type': 'web_search_tool_result', 'tool_use_id': 'srvtoolu_1',
             'content': {'type': 'web_search_tool_result_error', 'error_code': 'max_uses_exceeded'}}
    web = WebSearch(SimpleNamespace(messages=FakeMessages([message([SEARCH, error])])), 'm')
    result = await web.search('x')
    assert result.errors == ['max_uses_exceeded'] and result.sources == []


class FakeWeb:
    def __init__(self):
        self.calls = []

    async def search(self, query, allowed=(), blocked=()):
        self.calls.append((query, allowed, blocked))
        return SearchResult('token=abc123 summary', [Source('https://docs.k3s.io/x', 'X')], 1)


def toolbox(tmp_path, rules=RULES):
    path = tmp_path / 'permissions.yaml'
    path.write_text(rules)
    config = settings()
    config = config.__class__(**{**config.__dict__, 'permissions_file': str(path)})
    services = SimpleNamespace(web=FakeWeb())
    return Toolbox(build_web_tools(services, config)), services


async def test_allowed_sites_run_at_once(tmp_path):
    box, services = toolbox(tmp_path)
    result = await box.call('web_search', {'query': '  flannel   host-gw mtu ', 'reason': 'x'})
    assert not result.is_error
    assert services.web.calls == [('flannel host-gw mtu', ('kubernetes.io', 'docs.k3s.io'), ())]
    assert result.text.startswith('Searched the allowed sites for "flannel host-gw mtu" (1 search)')
    assert 'abc123' not in result.text and '- X: https://docs.k3s.io/x' in result.text
    assert box.command('web_search', {'query': 'q', 'anywhere': True}) == 'web search (anywhere): q'


async def test_anywhere_needs_approval(tmp_path):
    box, services = toolbox(tmp_path)
    nobody = await box.call('web_search', {'query': 'q', 'reason': 'x', 'anywhere': True})
    assert nobody.is_error and 'nobody can approve' in nobody.text
    asked = []

    async def approve(text):
        asked.append(text)
        return True, 'quan'

    token = current.set(Request(approve=approve))
    try:
        result = await box.call('web_search', {'query': 'arc runner timeout', 'reason': 'runner stuck',
                                               'anywhere': True})
        assert 'approved by quan' in result.text
        assert services.web.calls[-1] == ('arc runner timeout', (), ('pinterest.com',))
        assert 'arc runner timeout' in asked[0] and 'Why: runner stuck' in asked[0] and 'pinterest.com' in asked[0]
    finally:
        current.reset(token)

    async def refuse(text):
        return False, 'anh'

    token = current.set(Request(approve=refuse))
    try:
        result = await box.call('web_search', {'query': 'q', 'reason': 'x', 'anywhere': True})
        assert result.is_error and 'denied by anh' in result.text
        assert len(services.web.calls) == 1
    finally:
        current.reset(token)


async def test_empty_allow_list_asks(tmp_path):
    box, services = toolbox(tmp_path, 'command:\n  allow: []\n')
    result = await box.call('web_search', {'query': 'q', 'reason': 'x'})
    assert result.is_error and 'nobody can approve' in result.text and services.web.calls == []
    with pytest.raises(ToolError):
        await build_web_tools(services, settings())[0].func(query='   ', reason='x')
