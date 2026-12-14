import shlex
from typing import Any


def q(value: Any) -> str:
    return shlex.quote(str(value))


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
