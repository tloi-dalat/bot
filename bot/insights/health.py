import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from bot.ai.tools import ToolError
from bot.config import Settings
from bot.insights.changes import argocd_problems, format_changes, recent_changes
from bot.services import Services

WINDOW = '24h'

QUERIES = {
    'alerts': (
        'max by (alertname, severity, namespace) '
        f'(max_over_time(ALERTS{{alertstate="firing", alertname!="Watchdog"}}[{WINDOW}]))'
    ),
    'restarts': (
        'round(sum by (namespace, pod) '
        f'(increase(kube_pod_container_status_restarts_total[{WINDOW}]))) >= 1'
    ),
    'oom': (
        f'(increase(kube_pod_container_status_restarts_total[{WINDOW}]) >= 1) and on (namespace, pod, container) '
        '(kube_pod_container_status_last_terminated_reason{reason="OOMKilled"} == 1)'
    ),
    'cpu_peak': (
        'max by (instance) (max_over_time((1 - avg by (instance) '
        f'(rate(node_cpu_seconds_total{{mode="idle"}}[5m])))[{WINDOW}:5m]))'
    ),
    'memory_peak': (
        'max by (instance) (max_over_time((1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)'
        f'[{WINDOW}:5m]))'
    ),
    'disk': (
        'max by (instance, mountpoint) (1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs|ramfs"} '
        '/ node_filesystem_size_bytes{fstype!~"tmpfs|overlay|squashfs|ramfs"})'
    ),
    'near_memory_limit': (
        'max by (namespace, pod, container) (container_memory_working_set_bytes{container!=""}) '
        '/ max by (namespace, pod, container) (kube_pod_container_resource_limits{resource="memory"}) > 0.8'
    ),
    'requests': (
        'sum by (resource) (kube_pod_container_resource_requests{resource=~"cpu|memory"}) '
        '/ sum by (resource) (kube_node_status_allocatable{resource=~"cpu|memory"})'
    ),
}


LIMITS = {'cpu_peak': 0.8, 'memory_peak': 0.85, 'requests': 0.8, 'disk': 0.8}


def _percent(value: str) -> str:
    return f'{float(value):.0%}'


def _high(name: str, value: str) -> bool:
    return float(value) >= LIMITS[name]


def _vector(data: dict[str, Any]) -> list[tuple[dict[str, str], str]]:
    return [(item['metric'], item['value'][1]) for item in data.get('result', [])]


Finding = tuple[bool, str]


async def _check(name: str, build: Callable[[], Awaitable[list[Finding]]]) -> list[Finding]:
    try:
        return await build()
    except ToolError as error:
        return [(True, f'could not check {name}: {error}')]


async def collect(services: Services, settings: Settings) -> str:
    prometheus = services.prometheus

    async def query(name: str) -> list[tuple[dict[str, str], str]]:
        return _vector(await prometheus.query(QUERIES[name]))

    async def alerts() -> list[Finding]:
        firing_now = {
            (alert['labels'].get('alertname'), alert['labels'].get('namespace'))
            for alert in await services.alertmanager.alerts(include_silenced=False)
        }
        found: list[Finding] = []
        for metric, _ in sorted(await query('alerts'), key=lambda row: row[0].get('alertname', '')):
            key = (metric.get('alertname'), metric.get('namespace'))
            where = f' in {metric["namespace"]}' if metric.get('namespace') else ''
            name = f'{metric.get("alertname")} [{metric.get("severity", "-")}]{where}'
            if key in firing_now:
                found.append((True, f'{name} is still firing'))
            else:
                found.append((False, f'{name} fired in the last {WINDOW} and resolved'))
        return found or [(False, f'no alerts fired in the last {WINDOW}')]

    async def restarts() -> list[Finding]:
        oom = {(m.get('namespace'), m.get('pod')) for m, _ in await query('oom')}
        found: list[Finding] = []
        for metric, value in sorted(await query('restarts'), key=lambda row: -float(row[1])):
            key = (metric.get('namespace'), metric.get('pod'))
            reason = ' (OOMKilled)' if key in oom else ''
            found.append((True, f'{key[0]}/{key[1]}: {float(value):.0f} restarts in the last {WINDOW}{reason}'))
        return found or [(False, f'no pod restarts in the last {WINDOW}')]

    async def headroom() -> list[Finding]:
        found: list[Finding] = []

        async def rows(name: str) -> list[tuple[dict[str, str], str]]:
            try:
                return await query(name)
            except ToolError as error:
                found.append((True, f'could not check {name.replace("_", " ")}: {error}'))
                return []

        found += [(_high('cpu_peak', v), f'{m.get("instance")}: CPU peak {_percent(v)} in the last {WINDOW}')
                  for m, v in await rows('cpu_peak')]
        found += [(_high('memory_peak', v), f'{m.get("instance")}: memory peak {_percent(v)} in the last {WINDOW}')
                  for m, v in await rows('memory_peak')]
        found += [(_high('requests', v), f'pods request {_percent(v)} of allocatable {m.get("resource")}')
                  for m, v in await rows('requests')]
        found += [
            (_high('disk', v), f'disk {m.get("mountpoint")} on {m.get("instance")}: {_percent(v)} used')
            for m, v in await rows('disk') if float(v) >= 0.5
        ]
        found += [
            (True, f'{m.get("namespace")}/{m.get("pod")} ({m.get("container")}) uses {_percent(v)} '
                   'of its memory limit')
            for m, v in await rows('near_memory_limit')
        ]
        return found

    async def argocd() -> list[Finding]:
        problems = argocd_problems(await services.kube.argocd_applications(settings.argocd_namespace))
        found = [(True, f'Argo CD problem: {line}') for line in problems]
        return found or [(False, 'all Argo CD apps Synced and Healthy')]

    async def deploys() -> list[str]:
        try:
            revisions = await recent_changes(
                services.kube, services.repos, settings.argocd_namespace, settings.control_plane_repo, 24,
            )
        except ToolError as error:
            return [f'could not check deploys: {error}']
        return format_changes(revisions, 24).splitlines()

    groups = await asyncio.gather(
        _check('alerts', alerts), _check('restarts', restarts), _check('headroom', headroom),
        _check('Argo CD', argocd),
    )
    findings = [finding for group in groups for finding in group]
    notable = [text for flagged, text in findings if flagged]
    normal = [text for flagged, text in findings if not flagged]
    parts = [f'Health snapshot of the {settings.environment} cluster.']
    listed = '\n'.join(f'- {line}' for line in notable)
    parts.append(f'Worth a look:\n{listed}' if notable else 'Worth a look: nothing.')
    if normal:
        parts.append('Normal: ' + '; '.join(normal) + '.')
    parts.append('Deploys:\n' + '\n'.join(await deploys()))
    return '\n\n'.join(parts)
