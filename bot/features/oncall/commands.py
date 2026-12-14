import shlex
from typing import Any


def q(value: Any) -> str:
    return shlex.quote(str(value))


def get_pods(args: dict[str, Any]) -> str:
    command = f'kubectl -n {q(args["namespace"])} get pods'
    if args.get('label_selector'):
        command += f' -l {q(args["label_selector"])}'
    return command


def logs(args: dict[str, Any], default_lines: int, attach: bool = False) -> str:
    lines = min(int(args.get('lines') or (1000 if attach else 100)), default_lines)
    parts = ['kubectl', '-n', q(args['namespace']), 'logs', q(args['pod'])]
    if args.get('container'):
        parts += ['-c', q(args['container'])]
    parts.append(f'--tail={lines}')
    if args.get('previous'):
        parts.append('--previous')
    if args.get('since_minutes'):
        parts.append(f'--since={int(args["since_minutes"])}m')
    if attach:
        parts += ['>', q(f'{args["pod"]}.log')]
    return ' '.join(parts)


def get_events(args: dict[str, Any]) -> str:
    command = f'kubectl -n {q(args["namespace"])} get events --sort-by=.lastTimestamp'
    if args.get('name'):
        command += f' --field-selector involvedObject.name={q(args["name"])}'
    if args.get('warnings_only'):
        command += ' --field-selector type=Warning'
    return command


def top_pods(args: dict[str, Any]) -> str:
    scope = f'-n {q(args["namespace"])}' if args.get('namespace') else '-A'
    return f'kubectl top pods {scope} --sort-by={args.get("sort_by", "cpu")}'
