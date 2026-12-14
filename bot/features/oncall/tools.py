import re
import time
from datetime import datetime, timezone
from typing import Any

from bot.ai.tools import Tool, ToolError, ToolResult, boolean, integer, string, tool
from bot.config import Settings
from bot.core.parts import Artifact, ImagePart
from bot.core.redact import redact
from bot.features.oncall import commands, format as fmt
from bot.features.oncall.code_tools import build_code_tools
from bot.insights.health import collect
from bot.services import Services
from bot.services.charts import Series, line_chart

MAX_SERIES = 30
CHART_POINTS = 240
FILENAME = re.compile(r'[^A-Za-z0-9._-]+')


def build_tools(services: Services, settings: Settings) -> list[Tool]:
    oncall = settings.oncall
    namespaces = oncall.namespaces

    def check_namespace(namespace: str) -> str:
        if namespace not in namespaces:
            raise ToolError(f'Namespace {namespace} is not allowed. Allowed: {", ".join(namespaces)}.')
        return namespace

    async def resolve_pod(namespace: str, name: str) -> Any:
        pods = await services.kube.pods(check_namespace(namespace))
        exact = [pod for pod in pods if pod.metadata.name == name]
        if exact:
            return exact[0]
        matches = [pod for pod in pods if pod.metadata.name.startswith(name)]
        if len(matches) == 1:
            return matches[0]
        if matches:
            names = ', '.join(pod.metadata.name for pod in matches[:10])
            raise ToolError(f'{name} matches several pods: {names}. Pick one.')
        raise ToolError(f'No pod named {name} in {namespace}. Use list_pods first.')

    async def read_logs(
        namespace: str, pod: str, container: str | None, lines: int, previous: bool, since_minutes: int | None,
    ) -> tuple[str, str]:
        found = await resolve_pod(namespace, pod)
        text = await services.kube.logs(
            namespace, found.metadata.name, container, lines, previous,
            since_minutes * 60 if since_minutes else None,
        )
        return found.metadata.name, redact(text)

    def ns_label(prefix: str) -> Any:
        return lambda args: f'{prefix} {args.get("namespace", "")}'.strip()

    @tool(
        'list_pods',
        'List pods in a namespace with phase, ready containers, restarts, age, and waiting or last-exit reasons.',
        {
            'namespace': string('Kubernetes namespace.', list(namespaces)),
            'label_selector': string('Optional label selector, e.g. app.kubernetes.io/name=celery.'),
        },
        ('namespace',),
        label=ns_label('pods'),
        command=commands.get_pods,
    )
    async def list_pods(namespace: str, label_selector: str | None = None) -> str:
        pods = await services.kube.pods(check_namespace(namespace), label_selector)
        if not pods:
            return f'No pods in {namespace}.'
        now = datetime.now(timezone.utc)
        return '\n'.join(fmt.pod_line(pod, now) for pod in sorted(pods, key=lambda p: p.metadata.name))

    @tool(
        'pod_logs',
        f"Read the last lines of a pod's logs (at most {oncall.max_log_lines}). "
        'A unique name prefix is enough. Use previous=true for the container that crashed before the restart.',
        {
            'namespace': string('Kubernetes namespace.', list(namespaces)),
            'pod': string('Pod name or a unique prefix of it.'),
            'container': string('Container name, if the pod has more than one.'),
            'lines': integer('How many lines from the end.', 1, oncall.max_log_lines),
            'previous': boolean('Read the previous (crashed) container instead of the current one.'),
            'since_minutes': integer('Only lines from the last N minutes.', 1, 1440),
        },
        ('namespace', 'pod'),
        label=lambda args: f'logs {args["namespace"]}/{args["pod"]}' + (' (previous)' if args.get('previous') else ''),
        command=lambda args: commands.logs(args, oncall.max_log_lines),
    )
    async def pod_logs(
        namespace: str, pod: str, container: str | None = None, lines: int = 100,
        previous: bool = False, since_minutes: int | None = None,
    ) -> str:
        lines = max(1, min(lines, oncall.max_log_lines))
        name, text = await read_logs(namespace, pod, container, lines, previous, since_minutes)
        return f'Logs of {namespace}/{name}:\n{text}' if text.strip() else f'{namespace}/{name} has no log lines.'

    @tool(
        'attach_pod_logs',
        f'Attach up to {oncall.max_attached_log_lines} log lines of a pod as a file to your reply, '
        'without reading them yourself. Use it when the human wants the raw logs.',
        {
            'namespace': string('Kubernetes namespace.', list(namespaces)),
            'pod': string('Pod name or a unique prefix of it.'),
            'container': string('Container name, if the pod has more than one.'),
            'lines': integer('How many lines from the end.', 1, oncall.max_attached_log_lines),
            'previous': boolean('Use the previous (crashed) container.'),
        },
        ('namespace', 'pod'),
        label=lambda args: f'log file {args["namespace"]}/{args["pod"]}',
        command=lambda args: commands.logs(args, oncall.max_attached_log_lines, attach=True),
    )
    async def attach_pod_logs(
        namespace: str, pod: str, container: str | None = None, lines: int = 1000, previous: bool = False,
    ) -> ToolResult:
        lines = max(1, min(lines, oncall.max_attached_log_lines))
        name, text = await read_logs(namespace, pod, container, lines, previous, None)
        suffix = '-previous' if previous else ''
        artifact = Artifact(f'{name}{suffix}.log', text.encode(), f'Logs of {namespace}/{name}')
        count = len(text.splitlines())
        return ToolResult(f'Attached {count} lines as {artifact.filename}.', artifacts=[artifact])

    @tool(
        'events',
        'Recent Kubernetes events in a namespace, newest first, optionally only for one object.',
        {
            'namespace': string('Kubernetes namespace.', list(namespaces)),
            'name': string('Only events about this object (pod, deployment...).'),
            'warnings_only': boolean('Only Warning events.'),
        },
        ('namespace',),
        label=ns_label('events'),
        command=commands.get_events,
    )
    async def events(namespace: str, name: str | None = None, warnings_only: bool = False) -> str:
        items = await services.kube.events(check_namespace(namespace), name)
        if warnings_only:
            items = [item for item in items if item.type == 'Warning']
        items = sorted(items, key=fmt.event_time, reverse=True)[:30]
        if not items:
            return 'No matching events.'
        now = datetime.now(timezone.utc)
        return '\n'.join(fmt.event_line(item, now) for item in items)

    @tool(
        'workloads',
        'Deployments and StatefulSets in a namespace: replicas, ready, updated, images and failing conditions.',
        {'namespace': string('Kubernetes namespace.', list(namespaces))},
        ('namespace',),
        label=ns_label('workloads'),
        command=lambda args: f'kubectl -n {commands.q(args["namespace"])} get deployments,statefulsets',
    )
    async def workloads(namespace: str) -> str:
        check_namespace(namespace)
        lines = []
        for kind, items in (
            ('Deployment', await services.kube.deployments(namespace)),
            ('StatefulSet', await services.kube.statefulsets(namespace)),
        ):
            for item in items:
                status = item.status
                images = ', '.join(c.image for c in item.spec.template.spec.containers)
                problems = [
                    f'{c.type}={c.status} {c.reason or ""}: {c.message or ""}'.strip()
                    for c in (status.conditions or []) if c.status != 'True'
                ]
                stale = item.metadata.generation != status.observed_generation
                line = (
                    f'{kind} {item.metadata.name}: want {item.spec.replicas}, ready {status.ready_replicas or 0}, '
                    f'updated {status.updated_replicas or 0}{", rollout pending" if stale else ""}; {images}'
                )
                lines.append(f'{line}; {"; ".join(problems)}' if problems else line)
        return '\n'.join(lines) or f'No workloads in {namespace}.'

    @tool(
        'active_alerts',
        'Alerts firing right now in Alertmanager (not inhibited).',
        {'include_silenced': boolean('Also include silenced alerts.')},
        label=lambda _: 'alerts',
        command=lambda _: 'GET /api/v2/alerts?active=true',
    )
    async def active_alerts(include_silenced: bool = False) -> str:
        alerts = await services.alertmanager.alerts(include_silenced)
        if not alerts:
            return 'No active alerts.'
        lines = []
        for alert in sorted(alerts, key=lambda a: a.get('startsAt', '')):
            labels = alert.get('labels', {})
            annotations = alert.get('annotations', {})
            where = '/'.join(filter(None, [labels.get('namespace'), labels.get('pod') or labels.get('service')]))
            state = alert.get('status', {}).get('state', '')
            lines.append(
                f'{labels.get("alertname")} [{labels.get("severity", "-")}] {where} since '
                f'{fmt.ago(alert.get("startsAt"))} ago ({state}): {annotations.get("summary", "")}',
            )
        return '\n'.join(lines)

    @tool(
        'promql',
        f'Run an instant PromQL query against Prometheus. Returns at most {MAX_SERIES} series.',
        {'query': string('PromQL expression.')},
        ('query',),
        label=lambda _: 'PromQL',
        command=lambda args: f'promql: {args["query"]}',
    )
    async def promql(query: str) -> str:
        data = await services.prometheus.query(query)
        kind, result = data['resultType'], data['result']
        if kind == 'scalar' or kind == 'string':
            return f'{kind}: {result[1]}'
        if not result:
            return 'Empty result.'
        lines = []
        for item in result[:MAX_SERIES]:
            if kind == 'vector':
                lines.append(f'{fmt.labels_text(item["metric"])} => {item["value"][1]}')
            else:
                values = [float(v) for _, v in item['values']]
                lines.append(f'{fmt.labels_text(item["metric"])} => last {values[-1]} over {len(values)} samples')
        if len(result) > MAX_SERIES:
            lines.append(f'... {len(result) - MAX_SERIES} more series; aggregate the query.')
        return '\n'.join(lines)

    @tool(
        'promql_chart',
        'Draw a PromQL range query as a PNG line chart. The chart is attached to your reply and shown to you. '
        'Use it when a trend over time explains the problem.',
        {
            'query': string('PromQL expression; keep it to 10 series or fewer.'),
            'minutes': integer('How far back to look.', 5, 10080),
            'title': string('Chart title.'),
            'unit': string('Y axis unit, e.g. "%", "MiB", "req/s".'),
        },
        ('query',),
        label=lambda _: 'chart',
        command=lambda args: f'promql [{args.get("minutes", 60)}m]: {args["query"]}',
    )
    async def promql_chart(query: str, minutes: int = 60, title: str = '', unit: str = '') -> ToolResult:
        end = time.time()
        start = end - minutes * 60
        step = max(15, int(minutes * 60 / CHART_POINTS))
        data = await services.prometheus.query_range(query, start, end, step)
        result = data.get('result', [])
        if not result:
            return ToolResult('Empty result, no chart drawn.')
        series = [
            Series(fmt.labels_text(item['metric']) or query, [(float(t), float(v)) for t, v in item['values']])
            for item in result[:10]
        ]
        png = await line_chart(series, title or query, unit)
        stats = []
        for item in series:
            values = [v for _, v in item.points if v == v]
            if values:
                stats.append(
                    f'{item.label}: min {fmt.short_number(min(values))}, max {fmt.short_number(max(values))}, '
                    f'last {fmt.short_number(values[-1])}',
                )
        note = f' (showing 10 of {len(result)} series)' if len(result) > 10 else ''
        return ToolResult(
            f'Chart attached as chart.png{note}, last {minutes} minutes.\n' + '\n'.join(stats),
            images=[ImagePart(png, 'image/png', 'chart.png')],
            artifacts=[Artifact('chart.png', png, title or query)],
        )

    @tool(
        'nodes',
        'Node conditions (Ready, memory, disk and PID pressure), capacity and current CPU and memory use.',
        label=lambda _: 'nodes',
        command=lambda _: 'kubectl get nodes && kubectl top nodes',
    )
    async def nodes() -> str:
        items = await services.kube.nodes()
        try:
            usage = {item['metadata']['name']: item['usage'] for item in await services.kube.node_metrics()}
        except ToolError:
            usage = {}
        lines = []
        for node in items:
            name = node.metadata.name
            conditions = {c.type: c.status for c in node.status.conditions or []}
            flags = [key for key in ('MemoryPressure', 'DiskPressure', 'PIDPressure') if conditions.get(key) == 'True']
            allocatable = node.status.allocatable
            cpu = fmt.cpu_millicores(allocatable['cpu'])
            memory = fmt.memory_bytes(allocatable['memory'])
            used = usage.get(name)
            use = ''
            if used:
                used_cpu = fmt.cpu_millicores(used['cpu'])
                used_memory = fmt.memory_bytes(used['memory'])
                use = f', using CPU {used_cpu / cpu:.0%} and memory {used_memory / memory:.0%} ({fmt.mib(used_memory)})'
            lines.append(
                f'{name}: Ready={conditions.get("Ready")}{", " + ", ".join(flags) if flags else ""}; '
                f'allocatable {cpu / 1000:.1f} CPU, {fmt.mib(memory)}{use}',
            )
        return '\n'.join(lines)

    @tool(
        'top_pods',
        'Pods using the most CPU or memory right now (metrics-server).',
        {
            'namespace': string('Only this namespace; leave out for all allowed namespaces.', list(namespaces)),
            'sort_by': string('Sort key.', ['cpu', 'memory']),
            'limit': integer('How many pods.', 1, 30),
        },
        label=lambda args: 'top pods' + (f' {args["namespace"]}' if args.get('namespace') else ''),
        command=commands.top_pods,
    )
    async def top_pods(namespace: str | None = None, sort_by: str = 'cpu', limit: int = 10) -> str:
        items = await services.kube.pod_metrics(check_namespace(namespace) if namespace else None)
        rows = []
        for item in items:
            ns = item['metadata']['namespace']
            if ns not in namespaces:
                continue
            cpu = sum(fmt.cpu_millicores(c['usage']['cpu']) for c in item['containers'])
            memory = sum(fmt.memory_bytes(c['usage']['memory']) for c in item['containers'])
            rows.append((ns, item['metadata']['name'], cpu, memory))
        rows.sort(key=lambda row: row[2] if sort_by == 'cpu' else row[3], reverse=True)
        if not rows:
            return 'No pod metrics.'
        return '\n'.join(f'{ns}/{name}: {cpu:.0f}m CPU, {fmt.mib(memory)}' for ns, name, cpu, memory in rows[:limit])

    @tool(
        'celery_queue',
        'Length of the online-judge Celery queue, sampled twice 10 seconds apart, to see if it grows. '
        'A growing queue with a running worker usually means the worker is stuck.',
        label=lambda _: f'LLEN {settings.celery_queue}',
        command=lambda _: f'redis-cli -n {settings.celery_redis_db} LLEN {settings.celery_queue}  # twice, 10s apart',
    )
    async def celery_queue() -> str:
        first, second = await services.celery.sample(10)
        trend = 'growing' if second > first else 'draining' if second < first else 'steady'
        return f'Queue {settings.celery_queue}: {first} then {second} after 10s ({trend}).'

    @tool(
        'argocd_apps',
        'Argo CD applications with their sync and health status and the last sync result.',
        {'problems_only': boolean('Only apps that are not Synced and Healthy (default true).')},
        label=lambda _: 'Argo CD',
        command=lambda _: f'kubectl -n {settings.argocd_namespace} get applications',
    )
    async def argocd_apps(problems_only: bool = True) -> str:
        apps = await services.kube.argocd_applications(settings.argocd_namespace)
        lines = []
        for app in sorted(apps, key=lambda a: a['metadata']['name']):
            status = app.get('status', {})
            sync = status.get('sync', {}).get('status', '?')
            health = status.get('health', {}).get('status', '?')
            if problems_only and sync == 'Synced' and health == 'Healthy':
                continue
            operation = status.get('operationState', {})
            detail = f'; last sync {operation.get("phase")}: {operation.get("message", "")}' if operation else ''
            lines.append(f'{app["metadata"]["name"]}: {sync}, {health}{detail}'[:400])
        if not lines:
            return 'All applications are Synced and Healthy.' if problems_only else 'No applications.'
        return '\n'.join(lines)

    @tool(
        'health_snapshot',
        'The same checks as the daily health report: alerts fired and pod restarts in the last 24h, node headroom, '
        'pods near their memory limit, recent deploys and Argo CD problems. Use it for "how is the server doing".',
        label=lambda _: 'health snapshot',
        command=lambda _: 'promql + argocd: daily health checks',
    )
    async def health_snapshot() -> str:
        return await collect(services, settings)

    @tool(
        'attach_file',
        'Attach a text file you write (a summary, a config snippet, a command list) to your reply.',
        {
            'filename': string('File name with extension, e.g. timeline.md.'),
            'content': string('Full file content.'),
        },
        ('filename', 'content'),
        label=lambda args: f'file {args.get("filename", "")}',
        command=lambda args: f'write {args.get("filename", "")}',
    )
    async def attach_file(filename: str, content: str) -> ToolResult:
        safe = FILENAME.sub('-', filename).strip('.-') or 'file.txt'
        data = content.encode()
        if len(data) > 1_000_000:
            raise ToolError('The file is larger than 1 MB.')
        return ToolResult(f'Attached {safe}.', artifacts=[Artifact(safe, data)])

    return [
        list_pods, pod_logs, attach_pod_logs, events, workloads, active_alerts, promql, promql_chart,
        nodes, top_pods, celery_queue, argocd_apps, attach_file, health_snapshot,
        *build_code_tools(services, settings),
    ]
