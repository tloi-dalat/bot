import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web

from bot.ai.tools import ToolError, Toolbox
from bot.core.access import Policy
from bot.core.approval import ApprovalView, ask_on
from bot.features.oncall.context import Request, current
from bot.features.oncall.ops_tools import build_ops_tools
from bot.services import permissions
from bot.services.network import dns_lookup, http_check, tcp_check
from bot.services.shell import Shell
from tests.test_oncall_tools import settings

RULES = """
command:
  allow:
    - kubectl get *
    - kubectl logs *
    - grep *
    - head *
  deny:
    - kubectl * secret*
    - env
    - printenv*
    - "* /proc/*/environ*"
"""


def rules(tmp_path):
    path = tmp_path / 'permissions.yaml'
    path.write_text(RULES)
    return permissions.load(str(path))


def test_permission_decisions(tmp_path):
    loaded = rules(tmp_path)

    def decision(command):
        return permissions.decide(command, loaded).decision

    assert decision('kubectl get pods -n online-judge') == 'allow'
    assert decision('kubectl get') == 'allow'
    assert decision('kubectl logs site-1 -n online-judge | grep ERROR | head -20') == 'allow'
    assert decision('kubectl get pods; kubectl delete pod site-1') == 'ask'
    assert decision('kubectl get pods && rm -rf /tmp/x') == 'ask'
    assert decision('kubectl get pods > /tmp/out') == 'ask'
    assert decision('kubectl get pods $(whoami)') == 'ask'
    assert decision('kubectl rollout restart deploy/site -n online-judge') == 'ask'
    assert decision('kubectl -n online-judge get secret site-env -o yaml') == 'deny'
    assert decision('kubectl get pods | env') == 'deny'
    assert decision('cat /proc/1/environ') == 'deny'
    assert permissions.decide('kubectl get pods', permissions.Permissions()).decision == 'ask'
    with pytest.raises(ToolError):
        permissions.decide('   ', loaded)
    assert permissions.segments('a | b && c; d') == ['a', 'b', 'c', 'd']


def test_kubectl_flags_before_the_verb(tmp_path):
    loaded = rules(tmp_path)

    def decision(command):
        return permissions.decide(command, loaded).decision

    assert decision('kubectl -n platform get pods') == 'allow'
    assert decision('kubectl --namespace=platform -A get pods -o wide') == 'allow'
    assert decision('kubectl -nplatform --context dev logs deploy/bot --tail=80 | grep ERROR') == 'allow'
    assert decision('kubectl -n platform delete pod x') == 'ask'
    assert decision('kubectl -n platform get secret x -o yaml') == 'deny'
    assert decision('kubectl --kubeconfig /tmp/k get pods') == 'ask'
    assert decision('kubectl -n platform') == 'ask'
    assert permissions.kubectl_verb_first('kubectl -n p exec pod -- ls -l') == 'kubectl exec pod -n p -- ls -l'
    assert permissions.kubectl_verb_first('kubectl get pods -n p') == 'kubectl get pods -n p'


class FakeShell:
    def __init__(self, code=0, out='NAME READY\nsite-1 1/1\npassword=hunter2'):
        self.code, self.out, self.calls = code, out, []

    async def run(self, command, timeout):
        self.calls.append((command, timeout))
        return self.code, self.out


def toolbox(tmp_path, shell=None):
    path = tmp_path / 'permissions.yaml'
    path.write_text(RULES)
    config = settings()
    config = config.__class__(**{**config.__dict__, 'permissions_file': str(path)})
    services = SimpleNamespace(shell=shell or FakeShell(), http=None)
    return Toolbox(build_ops_tools(services, config)), services


async def test_run_command(tmp_path):
    box, services = toolbox(tmp_path)
    allowed = await box.call('run_command', {'command': 'kubectl get pods -n online-judge', 'reason': 'look'})
    assert allowed.text.startswith('exit code 0:\nNAME READY') and 'hunter2' not in allowed.text
    assert box.command('run_command', {'command': 'kubectl get pods'}) == 'kubectl get pods'
    denied = await box.call('run_command', {'command': 'kubectl get secret x', 'reason': 'x'})
    assert denied.is_error and 'deny rule' in denied.text
    nobody = await box.call('run_command', {'command': 'kubectl rollout restart deploy/site', 'reason': 'x'})
    assert nobody.is_error and 'nobody can approve' in nobody.text
    asked = []

    async def approve(text):
        asked.append(text)
        return True, 'quan'

    token = current.set(Request(approve=approve))
    try:
        result = await box.call('run_command', {
            'command': 'kubectl rollout restart deploy/celery -n online-judge', 'reason': 'worker stuck',
            'timeout_seconds': 999,
        })
        assert result.text.startswith('exit code 0, approved by quan:')
        assert 'rollout restart deploy/celery' in asked[0] and 'Why: worker stuck' in asked[0]
        assert services.shell.calls[-1] == ('kubectl rollout restart deploy/celery -n online-judge', 300)
    finally:
        current.reset(token)

    async def refuse(text):
        return False, 'anh'

    token = current.set(Request(approve=refuse))
    try:
        result = await box.call('run_command', {'command': 'kubectl delete pod site-1', 'reason': 'x'})
        assert result.is_error and 'denied by anh' in result.text
        assert len(services.shell.calls) == 2
    finally:
        current.reset(token)
    failing, _ = toolbox(tmp_path, FakeShell(1, 'Error from server (NotFound)'))
    result = await failing.call('run_command', {'command': 'kubectl get pod nope', 'reason': 'x'})
    assert result.is_error and result.text.startswith('exit code 1:')


async def test_shell_runs_with_clean_env_and_timeout(monkeypatch):
    monkeypatch.setenv('DISCORD_TOKEN', 'secret-token')
    code, out = await Shell().run('echo "token=[$DISCORD_TOKEN]"; echo $HOME; exit 3', 5)
    assert code == 3 and out.splitlines() == ['token=[]', '/tmp']
    code, out = await Shell().run('echo start; sleep 5; echo never', 0.5)
    assert code is None and out.strip() == 'start'


async def test_approval_view_only_allows_policy():
    policy = Policy(user_ids=frozenset({7}))
    view = ApprovalView(policy, timeout=5)
    stranger = SimpleNamespace(id=8, roles=[], display_name='x')
    interaction = MagicMock()
    interaction.user = stranger
    interaction.response.send_message = AsyncMock()
    assert not await view.interaction_check(interaction)
    owner = MagicMock()
    owner.user = SimpleNamespace(id=7, roles=[], display_name='quan')
    owner.message = SimpleNamespace(content='🔐 Run?')
    owner.response.edit_message = AsyncMock()
    assert await view.interaction_check(owner)
    await view._decide(owner, True)
    assert await view.decision == (True, 'quan')
    assert 'approved by quan' in owner.response.edit_message.await_args.kwargs['content']


def owner_interaction(message_content='🔐 Run?'):
    owner = MagicMock()
    owner.user = SimpleNamespace(id=7, roles=[], display_name='quan')
    owner.message = SimpleNamespace(content=message_content)
    owner.response.edit_message = AsyncMock()
    return owner


async def test_ask_on_edits_and_restores_the_message():
    message = MagicMock()
    message.edit = AsyncMock()
    policy = Policy(user_ids=frozenset({7}))
    task = asyncio.create_task(ask_on(message, 'working', policy, 'Run this?\n```\nkubectl delete pod x\n```'))
    await asyncio.sleep(0)
    first = message.edit.await_args_list[0].kwargs
    assert first['content'].startswith('🔐 Run this?') and first['suppress'] is True
    await first['view']._decide(owner_interaction(), True)
    assert await task == (True, 'quan')
    assert message.edit.await_args_list[-1].kwargs == {'content': 'working', 'view': None}

    message.edit.reset_mock()
    task = asyncio.create_task(ask_on(message, 'working', policy, 'Run?'))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert message.edit.await_args_list[-1].kwargs == {'content': 'working', 'view': None}


async def test_network_checks():
    async def hello(request):
        return web.Response(text='ok from test', headers={'Server': 'test'})

    app = web.Application()
    app.router.add_get('/', hello)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        assert 'open' in await tcp_check('127.0.0.1', port)
        async with aiohttp.ClientSession() as session:
            head, body = await http_check(session, f'http://127.0.0.1:{port}/')
            assert 'HTTP 200' in head and 'server: test' in head and body == 'ok from test'
            with pytest.raises(ToolError):
                await http_check(session, 'file:///etc/passwd')
            with pytest.raises(ToolError):
                await http_check(session, f'http://127.0.0.1:{port}/', 'POST')
    finally:
        await runner.cleanup()
    closed = await tcp_check('127.0.0.1', 1)
    assert 'refused' in closed.lower() or 'no answer' in closed
    with pytest.raises(ToolError):
        await dns_lookup('example.com', 'BOGUS')
    timed_out = await asyncio.wait_for(dns_lookup('example.com', 'A', '127.0.0.1', timeout=0.5), 5)
    assert 'example.com A' in timed_out
