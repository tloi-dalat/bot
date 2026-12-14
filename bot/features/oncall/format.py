from datetime import datetime, timezone
from typing import Any


def ago(moment: datetime | str | None, now: datetime | None = None) -> str:
    if moment is None:
        return '?'
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment.replace('Z', '+00:00'))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    seconds = int(((now or datetime.now(timezone.utc)) - moment).total_seconds())
    if seconds < 0:
        return '0s'
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    if days:
        return f'{days}d{hours}h'
    if hours:
        return f'{hours}h{minutes}m'
    if minutes:
        return f'{minutes}m'
    return f'{seconds}s'


def cpu_millicores(value: str) -> float:
    if value.endswith('n'):
        return int(value[:-1]) / 1_000_000
    if value.endswith('u'):
        return int(value[:-1]) / 1000
    if value.endswith('m'):
        return float(value[:-1])
    return float(value) * 1000


_MEMORY_UNITS = {
    'Ki': 1024, 'Mi': 1024 ** 2, 'Gi': 1024 ** 3, 'Ti': 1024 ** 4,
    'K': 1000, 'M': 1000 ** 2, 'G': 1000 ** 3, 'T': 1000 ** 4,
}


def memory_bytes(value: str) -> float:
    for suffix in ('Ki', 'Mi', 'Gi', 'Ti', 'K', 'M', 'G', 'T'):
        if value.endswith(suffix):
            return float(value[:-len(suffix)]) * _MEMORY_UNITS[suffix]
    return float(value)


def mib(value: float) -> str:
    return f'{value / 1024 ** 2:.0f}Mi'


def pod_line(pod: Any, now: datetime | None = None) -> str:
    statuses = pod.status.container_statuses or []
    ready = sum(1 for status in statuses if status.ready)
    restarts = sum(status.restart_count for status in statuses)
    notes = []
    for status in statuses:
        waiting = status.state.waiting if status.state else None
        if waiting and waiting.reason:
            notes.append(f'{status.name} waiting: {waiting.reason}')
        terminated = status.last_state.terminated if status.last_state else None
        if terminated and status.restart_count:
            notes.append(
                f'{status.name} last exit {terminated.exit_code} {terminated.reason or ""} '
                f'{ago(terminated.finished_at, now)} ago'.replace('  ', ' '),
            )
    phase = pod.status.phase
    if pod.metadata.deletion_timestamp:
        phase = 'Terminating'
    line = (
        f'{pod.metadata.name}  {phase}  ready {ready}/{len(statuses)}  restarts {restarts}  '
        f'age {ago(pod.metadata.creation_timestamp, now)}'
    )
    return line + (f'  ({"; ".join(notes)})' if notes else '')


def event_line(event: Any, now: datetime | None = None) -> str:
    when = event.last_timestamp or event.event_time or event.metadata.creation_timestamp
    obj = event.involved_object
    count = f' x{event.count}' if event.count and event.count > 1 else ''
    return f'{ago(when, now)} ago  {event.type}  {event.reason}  {obj.kind}/{obj.name}{count}: {event.message}'


def event_time(event: Any) -> datetime:
    when = event.last_timestamp or event.event_time or event.metadata.creation_timestamp
    return when or datetime.min.replace(tzinfo=timezone.utc)


def labels_text(labels: dict[str, str], skip: tuple[str, ...] = ('__name__',)) -> str:
    items = [f'{key}="{value}"' for key, value in sorted(labels.items()) if key not in skip]
    name = labels.get('__name__', '')
    return f'{name}{{{", ".join(items)}}}'


def short_number(value: float) -> str:
    if value != value:
        return 'NaN'
    magnitude = abs(value)
    if magnitude >= 1e9:
        return f'{value / 1e9:.2f}G'
    if magnitude >= 1e6:
        return f'{value / 1e6:.2f}M'
    if magnitude >= 1e4:
        return f'{value / 1e3:.1f}k'
    if magnitude >= 100 or value == int(value):
        return f'{value:.0f}'
    return f'{value:.3g}'
