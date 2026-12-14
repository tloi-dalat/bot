from datetime import datetime, timezone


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
