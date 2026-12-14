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


def _percent(value: str) -> str:
    return f'{float(value):.0%}'


def _vector(data: dict[str, Any]) -> list[tuple[dict[str, str], str]]:
    return [(item['metric'], item['value'][1]) for item in data.get('result', [])]


async def _section(title: str, build: Callable[[], Awaitable[list[str]]]) -> str:
    try:
        lines = await build()
    except ToolError as error:
        lines = [f'could not check: {error}']
    return f'## {title}\n' + ('\n'.join(f'- {line}' for line in lines) if lines else '- nothing to report')


async def collect(services: Services, settings: Settings) -> str:
    prometheus = services.prometheus

    async def query(name: str) -> list[tuple[dict[str, str], str]]:
        return _vector(await prometheus.query(QUERIES[name]))

    async def alerts() -> list[str]:
        firing_now = {
            (alert['labels'].get('alertname'), alert['labels'].get('namespace'))
            for alert in await services.alertmanager.alerts(include_silenced=False)
        }
        lines = []
        for metric, _ in sorted(await query('alerts'), key=lambda row: row[0].get('alertname', '')):
            key = (metric.get('alertname'), metric.get('namespace'))
            state = 'still firing' if key in firing_now else 'resolved'
            where = f' in {metric["namespace"]}' if metric.get('namespace') else ''
            lines.append(f'{metric.get("alertname")} [{metric.get("severity", "-")}]{where}: {state}')
        return lines

    async def restarts() -> list[str]:
        oom = {(m.get('namespace'), m.get('pod')) for m, _ in await query('oom')}
        lines = []
        for metric, value in sorted(await query('restarts'), key=lambda row: -float(row[1])):
            key = (metric.get('namespace'), metric.get('pod'))
            lines.append(f'{key[0]}/{key[1]}: {float(value):.0f} restarts' + (' (OOMKilled)' if key in oom else ''))
        return lines

    async def headroom() -> list[str]:
        lines: list[str] = []

        async def rows(name: str) -> list[tuple[dict[str, str], str]]:
            try:
                return await query(name)
            except ToolError as error:
                lines.append(f'could not check {name.replace("_", " ")}: {error}')
                return []

        lines += [f'{m.get("instance")}: CPU peak {_percent(v)}' for m, v in await rows('cpu_peak')]
        lines += [f'{m.get("instance")}: memory peak {_percent(v)}' for m, v in await rows('memory_peak')]
        lines += [f'requests vs allocatable {m.get("resource")}: {_percent(v)}' for m, v in await rows('requests')]
        lines += [
            f'disk {m.get("mountpoint")} on {m.get("instance")}: {_percent(v)} used'
            for m, v in await rows('disk') if float(v) >= 0.5
        ]
        lines += [
            f'{m.get("namespace")}/{m.get("pod")} ({m.get("container")}): {_percent(v)} of its memory limit'
            for m, v in await rows('near_memory_limit')
        ]
        return lines

    async def changes() -> list[str]:
        revisions = await recent_changes(
            services.kube, services.repos, settings.argocd_namespace, settings.control_plane_repo, 24,
        )
        text = format_changes(revisions, 24)
        problems = argocd_problems(await services.kube.argocd_applications(settings.argocd_namespace))
        lines = text.splitlines()
        lines += [f'Argo CD problem: {line}' for line in problems] or ['all Argo CD apps Synced and Healthy']
        return lines

    sections = await asyncio.gather(
        _section(f'Alerts fired in the last {WINDOW}', alerts),
        _section(f'Pod restarts in the last {WINDOW}', restarts),
        _section('Headroom', headroom),
        _section(f'Deploys in the last {WINDOW} and Argo CD', changes),
    )
    return f'# Health snapshot: {settings.environment}\n\n' + '\n\n'.join(sections)
