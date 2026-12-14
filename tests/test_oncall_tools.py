from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from bot.ai.tools import Toolbox
from bot.config import OncallSettings, Settings
from bot.features.oncall import format as fmt
from bot.features.oncall.tools import build_tools

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)


def settings():
    return Settings(
        environment='development', log_level='INFO', features=('oncall',), guild_ids=frozenset(), health_port=8080,
        discord_token='x', anthropic_api_key='x', anthropic_model='m', anthropic_max_tokens=100,
        anthropic_thinking='adaptive', anthropic_effort='',
        max_concurrent_requests=1, history_limit=20, prometheus_url='http://p', alertmanager_url='http://a',
        argocd_namespace='argocd', celery_redis_host='r', celery_redis_port=6379, celery_redis_db=2,
        celery_redis_password='', celery_queue='celery',
        github_app_id='', github_app_private_key='', github_owner='', github_repos=(),
        control_plane_repo='control-plane',
        repos_dir='/tmp/repos', repos_sync_interval=600, health_report_channel_id=None, health_report_time='00:00',
        health_report_timezone='Asia/Ho_Chi_Minh',
        oncall=OncallSettings(
            channel_ids=frozenset(), role_ids=frozenset(), user_ids=frozenset(),
            namespaces=('online-judge',), max_tool_calls=15, max_log_lines=200, max_attached_log_lines=5000,
        ),
    )


def make_pod(name, restarts=0, waiting=None, ready=True):
    terminated = SimpleNamespace(exit_code=137, reason='OOMKilled', finished_at=NOW - timedelta(minutes=5))
    status = SimpleNamespace(
        name='app', ready=ready, restart_count=restarts,
        state=SimpleNamespace(waiting=SimpleNamespace(reason=waiting) if waiting else None),
        last_state=SimpleNamespace(terminated=terminated if restarts else None),
    )
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, creation_timestamp=NOW - timedelta(hours=2), deletion_timestamp=None),
        status=SimpleNamespace(phase='Running', container_statuses=[status]),
    )


class FakeKube:
    def __init__(self):
        self.log_calls = []

    async def pods(self, namespace, selector=None):
        return [make_pod('celery-abc', restarts=3, waiting='CrashLoopBackOff', ready=False), make_pod('site-xyz')]

    async def logs(self, namespace, pod, container, tail, previous, since):
        self.log_calls.append((pod, tail, previous))
        return 'started\nREDIS_PASSWORD=hunter2\nworker ready'


class FakeCelery:
    def __init__(self, values):
        self.values = values

    async def sample(self, interval):
        return self.values


class FakePrometheus:
    async def query_range(self, query, start, end, step):
        return {'result': [{'metric': {'pod': 'site'}, 'values': [[start, '1'], [end, '3']]}]}


@pytest.fixture
def box():
    services = SimpleNamespace(
        kube=FakeKube(), celery=FakeCelery((5, 9)), prometheus=FakePrometheus(), alertmanager=None,
        repos=SimpleNamespace(enabled=False, repos={}),
    )
    return Toolbox(build_tools(services, settings())), services


async def test_list_pods(box):
    toolbox, _ = box
    result = await toolbox.call('list_pods', {'namespace': 'online-judge'})
    assert 'celery-abc  Running  ready 0/1  restarts 3' in result.text
    assert 'CrashLoopBackOff' in result.text and 'OOMKilled' in result.text


async def test_namespace_not_allowed(box):
    toolbox, _ = box
    result = await toolbox.call('list_pods', {'namespace': 'infisical'})
    assert result.is_error and 'not allowed' in result.text


async def test_pod_logs_prefix_cap_and_redaction(box):
    toolbox, services = box
    result = await toolbox.call('pod_logs', {'namespace': 'online-judge', 'pod': 'celery', 'lines': 9999})
    assert 'hunter2' not in result.text
    assert services.kube.log_calls == [('celery-abc', 200, False)]
    assert toolbox.label('pod_logs', {'namespace': 'online-judge', 'pod': 'celery'}) == 'logs online-judge/celery'
    arguments = {'namespace': 'online-judge', 'pod': 'celery', 'lines': 9999, 'previous': True}
    command = toolbox.command('pod_logs', arguments)
    assert command == 'kubectl -n online-judge logs celery --tail=200 --previous'


async def test_attach_pod_logs(box):
    toolbox, _ = box
    result = await toolbox.call('attach_pod_logs', {'namespace': 'online-judge', 'pod': 'site', 'previous': True})
    assert result.artifacts[0].filename == 'site-xyz-previous.log'
    assert b'hunter2' not in result.artifacts[0].data


async def test_celery_queue(box):
    toolbox, _ = box
    result = await toolbox.call('celery_queue', {})
    assert result.text == 'Queue celery: 5 then 9 after 10s (growing).'


async def test_promql_chart(box):
    toolbox, _ = box
    result = await toolbox.call('promql_chart', {'query': 'up', 'minutes': 30})
    assert result.artifacts[0].filename == 'chart.png'
    assert result.artifacts[0].data.startswith(b'\x89PNG')
    assert result.images and 'max 3' in result.text


async def test_attach_file_sanitizes_name(box):
    toolbox, _ = box
    result = await toolbox.call('attach_file', {'filename': '../etc/pass wd.md', 'content': 'x'})
    assert result.artifacts[0].filename == 'etc-pass-wd.md'


def test_format_helpers():
    assert fmt.ago(NOW - timedelta(hours=3, minutes=12), NOW) == '3h12m'
    assert fmt.cpu_millicores('250000000n') == 250
    assert fmt.memory_bytes('512Mi') == 512 * 1024 ** 2
    assert fmt.short_number(12345) == '12.3k'
