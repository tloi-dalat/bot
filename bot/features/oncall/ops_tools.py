from bot.ai.tools import Tool, ToolError, ToolResult, integer, string, tool
from bot.config import Settings
from bot.core.redact import redact
from bot.features.oncall.context import current
from bot.services import Services
from bot.services import permissions as rules
from bot.services.network import RECORD_TYPES, dns_lookup, http_check, tcp_check

MAX_LINES = 300
MAX_CHARS = 30_000
FENCE = '```'


def clip(text: str) -> str:
    lines = text.rstrip().splitlines()
    if len(lines) > MAX_LINES:
        lines = [f'… {len(lines) - MAX_LINES} earlier lines cut'] + lines[-MAX_LINES:]
    text = '\n'.join(lines)
    return text if len(text) <= MAX_CHARS else '…' + text[-MAX_CHARS:]


def approval_text(command: str, reason: str, where: str = 'in the bot pod') -> str:
    shown = command.replace(FENCE, '`​``')
    return f'Run this command {where}?\n{FENCE}sh\n{shown[:1500]}\n{FENCE}\nWhy: {redact(reason)[:300]}'


async def approve(verdict: rules.Verdict, text: str) -> tuple[bool, str, ToolResult | None]:
    if verdict.decision == 'deny':
        raise ToolError(f'Denied: the command {verdict.reason}.')
    if verdict.decision == 'allow':
        return True, '', None
    request = current.get()
    if request.approve is None:
        raise ToolError('This command needs approval, and nobody can approve it here.')
    approved, approver = await request.approve(text)
    if approved:
        return True, approver, None
    message = f'The command was denied by {approver}.' if approver else 'Nobody approved the command in time.'
    return False, approver, ToolResult(message, is_error=True)


def result(code: int | None, out: str, timeout: int, approver: str) -> ToolResult:
    status = f'stopped after {timeout}s' if code is None else f'exit code {code}'
    who = f', approved by {approver}' if approver else ''
    return ToolResult(f'{status}{who}:\n{clip(redact(out)) or "(no output)"}', is_error=code != 0)


def build_ops_tools(services: Services, settings: Settings) -> list[Tool]:

    @tool(
        'run_command',
        'Run a shell command (bash) in the bot pod, which has kubectl with cluster-admin rights, curl, dig, jq '
        'and nc. Read-only commands such as "kubectl get ..." may run at once; anything else waits until a human '
        'presses Run in Discord, and some commands are denied. Prefer read-only commands, one clear step at a '
        'time, and never print secrets.',
        {
            'command': string('The exact bash command.'),
            'reason': string('One short sentence shown to the human who approves it.'),
            'timeout_seconds': integer('Stop the command after this many seconds.', 1, 300),
        },
        ('command', 'reason'),
        label=lambda args: ' '.join(str(args.get('command', '')).split()[:3]),
        command=lambda args: str(args.get('command', '')),
        timeout=420,
    )
    async def run_command(command: str, reason: str, timeout_seconds: int = 60) -> ToolResult:
        verdict = rules.decide(command, rules.load(settings.permissions_file))
        approved, approver, refusal = await approve(verdict, approval_text(command, reason))
        if refusal:
            return refusal
        timeout = max(1, min(timeout_seconds, 300))
        code, out = await services.shell.run(command, timeout)
        return result(code, out, timeout, approver)

    @tool(
        'host_command',
        'Run a shell command on the VPS itself as root, through a short-lived privileged pod with chroot, for '
        'things the bot pod cannot see: timedatectl, chronyc, systemctl, journalctl, uptime, free, df, ping, mtr, '
        'dmesg, apt. Read-only commands from the host rules may run at once; anything else waits until a human '
        'presses Run in Discord, and some commands are denied. Never change the host unless a human asked for it.',
        {
            'command': string('The exact shell command to run on the host.'),
            'reason': string('One short sentence shown to the human who approves it.'),
            'timeout_seconds': integer('Stop the command after this many seconds.', 1, 300),
            'node': string('Node name; leave empty on a single-node cluster.'),
        },
        ('command', 'reason'),
        label=lambda args: 'host: ' + ' '.join(str(args.get('command', '')).split()[:3]),
        command=lambda args: f'[host] {args.get("command", "")}',
        timeout=520,
    )
    async def host_command(command: str, reason: str, timeout_seconds: int = 60, node: str = '') -> ToolResult:
        verdict = rules.decide(command, rules.load(settings.permissions_file), 'host')
        target = await services.host.pick_node(node)
        approved, approver, refusal = await approve(
            verdict, approval_text(command, reason, f'on the VPS ({target}) as root'),
        )
        if refusal:
            return refusal
        timeout = max(1, min(timeout_seconds, 300))
        code, out = await services.host.run(command, target, timeout)
        return result(code, out, timeout, approver)

    @tool(
        'dns_lookup',
        'Resolve a name from inside the cluster with its DNS (CoreDNS and search domains), like dig.',
        {
            'name': string('Name to resolve, e.g. "site.online-judge" or "tloi.vn".'),
            'record_type': string('Record type.', RECORD_TYPES),
            'server': string('Optional DNS server IP to ask instead, e.g. "1.1.1.1".'),
        },
        ('name',),
        label=lambda args: f'dns {args.get("name")}',
        command=lambda args: f'dig +short {args.get("name")} {args.get("record_type", "A")}' + (
            f' @{args["server"]}' if args.get('server') else ''),
    )
    async def dns(name: str, record_type: str = 'A', server: str | None = None) -> str:
        return await dns_lookup(name, record_type, server)

    @tool(
        'tcp_check',
        'Check whether a TCP port is reachable from inside the cluster (from the bot pod), like nc -z.',
        {'host': string('Host name or IP.'), 'port': integer('Port.', 1, 65535)},
        ('host', 'port'),
        label=lambda args: f'tcp {args.get("host")}:{args.get("port")}',
        command=lambda args: f'nc -zv -w 5 {args.get("host")} {args.get("port")}',
    )
    async def tcp(host: str, port: int) -> str:
        return await tcp_check(host, port)

    @tool(
        'http_check',
        'Request a URL from inside the cluster (from the bot pod) and report status, timing, a few headers and the '
        'start of the body, like curl. Only GET and HEAD.',
        {'url': string('http:// or https:// URL.'), 'method': string('Method.', ['GET', 'HEAD'])},
        ('url',),
        label=lambda args: f'http {args.get("url")}',
        command=lambda args: f'curl -sS -X {args.get("method", "GET")} -o - -w "%{{http_code}}" {args.get("url")}',
    )
    async def http(url: str, method: str = 'GET') -> str:
        head, body = await http_check(services.http, url, method)
        return redact(head + (f'\nbody: {body}' if body.strip() else ''))

    return [run_command, host_command, dns, tcp, http]
