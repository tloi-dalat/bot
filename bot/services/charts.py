import asyncio
import io
from dataclasses import dataclass
from datetime import datetime, timezone

import matplotlib.dates as mdates
from matplotlib.figure import Figure

BACKGROUND = '#2b2d31'
FOREGROUND = '#dbdee1'
GRID = '#3f4147'
PALETTE = ['#5865f2', '#57f287', '#fee75c', '#eb459e', '#ed4245', '#3ba55d', '#faa61a', '#00b0f4']


@dataclass(frozen=True)
class Series:
    label: str
    points: list[tuple[float, float]]


def _render(series: list[Series], title: str, unit: str) -> bytes:
    figure = Figure(figsize=(10, 4.5), dpi=110, facecolor=BACKGROUND)
    axis = figure.add_subplot()
    axis.set_facecolor(BACKGROUND)
    for index, item in enumerate(series):
        times = [datetime.fromtimestamp(t, tz=timezone.utc) for t, _ in item.points]
        values = [v for _, v in item.points]
        axis.plot(times, values, label=item.label, linewidth=1.6, color=PALETTE[index % len(PALETTE)])
    axis.set_title(title, color=FOREGROUND, fontsize=11, loc='left')
    axis.set_ylabel(unit, color=FOREGROUND)
    axis.set_xlabel('UTC', color=FOREGROUND, fontsize=8)
    axis.tick_params(colors=FOREGROUND, labelsize=8)
    axis.grid(color=GRID, linewidth=0.6)
    axis.xaxis.set_major_formatter(mdates.DateFormatter('%H:%M', tz=timezone.utc))
    for spine in axis.spines.values():
        spine.set_color(GRID)
    if 1 < len(series) <= 10:
        legend = axis.legend(fontsize=7, facecolor=BACKGROUND, edgecolor=GRID, loc='upper left')
        for text in legend.get_texts():
            text.set_color(FOREGROUND)
    figure.tight_layout()
    buffer = io.BytesIO()
    figure.savefig(buffer, format='png', facecolor=BACKGROUND)
    return buffer.getvalue()


async def line_chart(series: list[Series], title: str, unit: str = '') -> bytes:
    return await asyncio.to_thread(_render, series, title, unit)
