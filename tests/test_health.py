from types import SimpleNamespace

from bot.ai.agent import AgentResult
from bot.ai.tools import ToolError
from bot.features.health.report import HealthReport, parse_time
from bot.insights.health import QUERIES, collect
from tests.test_oncall_tools import settings


class FakePrometheus:
    def __init__(self):
        self.results = {
            QUERIES['alerts']: [
                ({'alertname': 'ContainerOOMKilled', 'severity': 'warning', 'namespace': 'online-judge'}, '1'),
            ],
            QUERIES['restarts']: [({'namespace': 'online-judge', 'pod': 'site-1'}, '3')],
            QUERIES['oom']: [({'namespace': 'online-judge', 'pod': 'site-1', 'container': 'app'}, '3')],
            QUERIES['cpu_peak']: [({'instance': 'chall'}, '0.91')],
            QUERIES['memory_peak']: [({'instance': 'chall'}, '0.62')],
            QUERIES['disk']: [({'instance': 'chall', 'mountpoint': '/'}, '0.4')],
            QUERIES['requests']: [({'resource': 'cpu'}, '0.7')],
        }

    async def query(self, expr):
        if expr == QUERIES['near_memory_limit']:
            raise ToolError('Prometheus returned 503')
        return {'result': [{'metric': m, 'value': [0, v]} for m, v in self.results.get(expr, [])]}


class FakeAlertmanager:
    async def alerts(self, include_silenced):
        return [{'labels': {'alertname': 'ContainerOOMKilled', 'namespace': 'online-judge'}}]


class FakeKube:
    async def argocd_applications(self, namespace):
        return [{'metadata': {'name': 'online-judge-site'},
                 'status': {'sync': {'status': 'OutOfSync'}, 'health': {'status': 'Degraded'}, 'history': []}}]


def services():
    return SimpleNamespace(
        prometheus=FakePrometheus(), alertmanager=FakeAlertmanager(), kube=FakeKube(),
        repos=SimpleNamespace(enabled=False, repos={}),
    )


async def test_collect_snapshot():
    text = await collect(services(), settings())
    assert 'ContainerOOMKilled [warning] in online-judge: still firing' in text
    assert 'online-judge/site-1: 3 restarts (OOMKilled)' in text
    assert 'chall: CPU peak 91%' in text and 'disk' not in text
    assert 'could not check near memory limit: Prometheus returned 503' in text
    assert 'Argo CD problem: online-judge-site: OutOfSync, Degraded' in text
    assert 'No Argo CD deploys in the last 24h.' in text


class FakeAgent:
    def __init__(self):
        self.calls = []

    async def run(self, system, turns, toolbox, max_tool_calls, observer=None):
        self.calls.append((system, turns, toolbox.schemas(), max_tool_calls))
        return AgentResult('⚠️ Worth a look: site OOM killed 3 times.')


async def ready():
    return None


async def test_report_write():
    agent = FakeAgent()
    bot = SimpleNamespace(
        settings=settings(), services=SimpleNamespace(**vars(services()), agent=agent), wait_until_ready=ready,
    )
    report = HealthReport(bot)
    text, snapshot = await report.write()
    assert text.startswith('⚠️')
    system, turns, schemas, calls = agent.calls[0]
    assert 'development cluster' in system and schemas == [] and calls == 0
    assert turns[0].parts[0].text == snapshot


def test_parse_time():
    moment = parse_time('00:00', 'Asia/Ho_Chi_Minh')
    assert (moment.hour, moment.minute, str(moment.tzinfo)) == (0, 0, 'Asia/Ho_Chi_Minh')
