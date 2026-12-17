from types import SimpleNamespace

import pytest

from bot.ai.tools import ToolError, Toolbox
from bot.features.oncall.context import Request, current
from bot.features.oncall.ops_tools import build_ops_tools
from bot.services import host as host_module
from bot.services import permissions
from bot.services.host import Host, host_pod
from tests.test_oncall_tools import settings

RULES = """
command:
  allow:
    - kubectl get *
host:
  allow:
    - timedatectl status
    - chronyc tracking
    - journalctl *
  deny:
    - reboot*
    - rm *
"""


def status(phase, terminated=None, waiting=None):
    state = SimpleNamespace(terminated=terminated, waiting=waiting)
    return SimpleNamespace(status=SimpleNamespace(phase=phase, container_statuses=[SimpleNamespace(state=state)]))


class FakeKube:
    def __init__(self, states, logs='System clock synchronized: yes'):
        self.states, self.logs = list(states), logs
        self.created, self.deleted = [], []

    async def nodes(self):
        return [SimpleNamespace(metadata=SimpleNamespace(name='ypy'))]

    async def create_pod(self, namespace, pod):
        self.created.append((namespace, pod))

    async def read_pod(self, namespace, name):
        if name == 'bot-7d9f':
            container = SimpleNamespace(image='ghcr.io/tloi-dalat/platform-bot:0.0.0')
            return SimpleNamespace(spec=SimpleNamespace(containers=[container]))
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    async def pod_logs(self, namespace, name):
        return self.logs

    async def delete_pod(self, namespace, name):
        self.deleted.append(name)


def test_host_pod_spec():
    pod = host_pod('bot-host-1', 'ypy', 'ghcr.io/tloi-dalat/platform-bot:0.0.0', 'timedatectl status', 30)
    spec, container = pod.spec, pod.spec.containers[0]
    assert container.image_pull_policy == 'IfNotPresent' and container.security_context.run_as_user == 0
    assert spec.node_name == 'ypy' and spec.host_pid and spec.host_network and spec.restart_policy == 'Never'
    assert spec.automount_service_account_token is False and spec.volumes[0].host_path.path == '/'
    assert container.security_context.privileged is True
    assert container.command == ['chroot', '/host', 'timeout', '-k', '5', '30', '/bin/sh', '-c', 'timedatectl status']


async def test_host_run_reads_output_and_cleans_up(monkeypatch):
    monkeypatch.setattr(host_module, 'POLL', 0)
    done = SimpleNamespace(exit_code=0)
    kube = FakeKube([status('Pending'), status('Running'), status('Succeeded', terminated=done)])
    host = Host(lambda: kube, 'platform', 'bot-7d9f')
    assert await host.run('timedatectl status', 'ypy', 30) == (0, 'System clock synchronized: yes')
    namespace, pod = kube.created[0]
    assert namespace == 'platform' and kube.deleted == [pod.metadata.name]
    assert pod.spec.containers[0].image == 'ghcr.io/tloi-dalat/platform-bot:0.0.0'

    kube = FakeKube([status('Failed', terminated=SimpleNamespace(exit_code=124))], 'partial')
    assert await Host(lambda: kube, 'platform', 'bot-7d9f').run('sleep 99', 'ypy', 1) == (None, 'partial')

    pull = SimpleNamespace(reason='ImagePullBackOff', message='not found')
    kube = FakeKube([status('Pending', waiting=pull)])
    with pytest.raises(ToolError, match='ImagePullBackOff'):
        await Host(lambda: kube, 'platform', 'bot-7d9f').run('uptime', 'ypy', 5)
    assert len(kube.deleted) == 1


async def test_pick_node():
    host = Host(lambda: FakeKube([]), 'platform', 'bot-7d9f')
    assert await host.pick_node() == 'ypy'
    with pytest.raises(ToolError, match='which pod'):
        await Host(lambda: FakeKube([]), 'platform', '').image()
    with pytest.raises(ToolError, match='No node named'):
        await host.pick_node('other')


class FakeHost:
    def __init__(self):
        self.calls = []

    async def pick_node(self, node=''):
        return node or 'ypy'

    async def run(self, command, node, timeout):
        self.calls.append((command, node, timeout))
        return 0, 'ok token=abc123'


def toolbox(tmp_path):
    path = tmp_path / 'permissions.yaml'
    path.write_text(RULES)
    config = settings()
    config = config.__class__(**{**config.__dict__, 'permissions_file': str(path)})
    services = SimpleNamespace(host=FakeHost(), shell=None)
    return Toolbox(build_ops_tools(services, config)), services, permissions.load(str(path))


async def test_host_command_rules(tmp_path):
    box, services, loaded = toolbox(tmp_path)
    assert permissions.decide('chronyc tracking', loaded, 'host').decision == 'allow'
    assert permissions.decide('chronyc tracking', loaded).decision == 'ask'
    assert permissions.decide('apt install chrony', loaded, 'host').decision == 'ask'

    result = await box.call('host_command', {'command': 'timedatectl status', 'reason': 'clock'})
    assert not result.is_error and services.host.calls == [('timedatectl status', 'ypy', 60)]
    assert 'abc123' not in result.text and result.text.startswith('exit code 0:')

    denied = await box.call('host_command', {'command': 'reboot now', 'reason': 'x'})
    assert denied.is_error and 'deny rule' in denied.text

    nobody = await box.call('host_command', {'command': 'apt install chrony', 'reason': 'no ntp'})
    assert nobody.is_error and 'nobody can approve' in nobody.text
    asked = []

    async def approve(text):
        asked.append(text)
        return True, 'quan'

    token = current.set(Request(approve=approve))
    try:
        result = await box.call('host_command', {'command': 'apt install chrony', 'reason': 'no ntp'})
    finally:
        current.reset(token)
    assert 'approved by quan' in result.text and services.host.calls[-1][0] == 'apt install chrony'
    assert asked[0].startswith('Run this command on the VPS (ypy) as root?')
    assert box.command('host_command', {'command': 'uptime'}) == '[host] uptime'
