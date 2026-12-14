import re
import time
from typing import Any

from bot.ai.tools import Tool, ToolError, ToolResult, boolean, integer, string, tool
from bot.config import Settings
from bot.core.parts import Artifact, ImagePart
from bot.core.redact import redact
from bot.features.oncall import commands, format as fmt
from bot.features.oncall.code_tools import build_code_tools
from bot.features.oncall.memory_tools import build_memory_tools
from bot.features.oncall.ops_tools import build_ops_tools
from bot.features.oncall.web_tools import build_web_tools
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
        raise ToolError(f'No pod named {name} in {namespace}. Find it with kubectl get pods first.')

    async def read_logs(
        namespace: str, pod: str, container: str | None, lines: int, previous: bool, since_minutes: int | None,
    ) -> tuple[str, str]:
        found = await resolve_pod(namespace, pod)
        text = await services.kube.logs(
            namespace, found.metadata.name, container, lines, previous,
            since_minutes * 60 if since_minutes else None,
        )
        return found.metadata.name, redact(text)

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
        'health_snapshot',
        'A health snapshot: alerts fired and pod restarts in the last 24h, node headroom, '
        'pods near their memory limit, recent deploys and Argo CD problems. Use it for "how is the server doing".',
        label=lambda _: 'health snapshot',
        command=lambda _: 'promql + argocd: health checks',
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
        attach_pod_logs, active_alerts, promql, promql_chart, attach_file, health_snapshot,
        *build_code_tools(services, settings),
        *build_memory_tools(services),
        *build_ops_tools(services, settings),
        *build_web_tools(services, settings),
    ]
