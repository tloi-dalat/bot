from types import SimpleNamespace

from bot.ai.tools import ToolError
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
    worth, normal, deploys = text.split('\n\n')[1:]
    assert worth.splitlines() == [
        'Worth a look:',
        '- ContainerOOMKilled [warning] in online-judge is still firing',
        '- online-judge/site-1: 3 restarts in the last 24h (OOMKilled)',
        '- chall: CPU peak 91% in the last 24h',
        '- could not check near memory limit: Prometheus returned 503',
        '- Argo CD problem: online-judge-site: OutOfSync, Degraded',
    ]
    assert normal == ('Normal: chall: memory peak 62% in the last 24h; pods request 70% of allocatable cpu.')
    assert 'disk' not in text and deploys == 'Deploys:\nNo Argo CD deploys in the last 24h.'
