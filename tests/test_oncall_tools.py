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
        max_concurrent_requests=1, history_limit=20, persona='',
        conversation_retention_days=90, prometheus_url='http://p', alertmanager_url='http://a',
        argocd_namespace='argocd',
        github_app_id='', github_app_private_key='', github_owner='', github_repos=(),
        control_plane_repo='control-plane',
        repos_dir='/tmp/repos', repos_sync_interval=600,
        database_host='', database_port=5432, database_name='bot',
        database_user='bot', database_password='', database_sslmode='prefer', permissions_file='',
        host_image='busybox:1.37',
        oncall=OncallSettings(
            channel_ids=frozenset(), role_ids=frozenset(), user_ids=frozenset(),
            namespaces=('online-judge',), max_tool_calls=15, max_attached_log_lines=5000,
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


class FakePrometheus:
    async def query_range(self, query, start, end, step):
        return {'result': [{'metric': {'pod': 'site'}, 'values': [[start, '1'], [end, '3']]}]}


@pytest.fixture
def box():
    services = SimpleNamespace(
        kube=FakeKube(), prometheus=FakePrometheus(), alertmanager=None,
        repos=SimpleNamespace(enabled=False, repos={}), memory=SimpleNamespace(enabled=False),
    )
    return Toolbox(build_tools(services, settings())), services


async def test_attach_pod_logs_prefix_cap_and_namespace(box):
    toolbox, services = box
    result = await toolbox.call('attach_pod_logs', {'namespace': 'online-judge', 'pod': 'celery', 'lines': 99999})
    assert result.artifacts[0].filename == 'celery-abc.log'
    assert services.kube.log_calls[-1] == ('celery-abc', 5000, False)
    arguments = {'namespace': 'online-judge', 'pod': 'celery', 'lines': 99999, 'previous': True}
    assert toolbox.command('attach_pod_logs', arguments) == (
        'kubectl -n online-judge logs celery --tail=5000 --previous > celery.log')
    refused = await toolbox.call('attach_pod_logs', {'namespace': 'infisical', 'pod': 'x'})
    assert refused.is_error and 'not allowed' in refused.text


async def test_attach_pod_logs(box):
    toolbox, _ = box
    result = await toolbox.call('attach_pod_logs', {'namespace': 'online-judge', 'pod': 'site', 'previous': True})
    assert result.artifacts[0].filename == 'site-xyz-previous.log'
    assert b'hunter2' not in result.artifacts[0].data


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
    assert fmt.short_number(12345) == '12.3k'


def test_persona_is_added_only_when_set():
    from bot.features.oncall.prompt import system_prompt

    plain = system_prompt(settings())
    assert '<persona>' not in plain
    config = settings()
    config = config.__class__(**{**config.__dict__, 'persona': 'Cheerful guitarist.'})
    text = system_prompt(config)
    assert '<persona>\nCheerful guitarist.\n</persona>' in text and 'never in tool inputs' in text
    assert 'you are still this on-call assistant' in text
    assert text.index('</examples>') < text.index('<persona>') < text.index('Security:') and len(text) > len(plain)
