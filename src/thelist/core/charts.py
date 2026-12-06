"""Tiny server-side SVG line charts for the admin dashboards.

No JavaScript and no inline styles (the CSP forbids them): colours come from classes in
static/css/dashboard.css.
"""

from datetime import datetime

from django.utils.html import escape

PAD_LEFT, PAD_RIGHT, PAD_TOP, PAD_BOTTOM = 56, 12, 12, 24


def _num(value: float, unit: str) -> str:
    text = f"{value:.0f}" if value >= 10 or value == int(value) else f"{value:.1f}"
    return f"{text} {unit}".strip()


def line_chart_svg(
    series: dict[str, list[tuple[datetime, float]]],
    *,
    height: int = 160,
    width: int = 640,
    unit: str = "",
) -> str:
    open_tag = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'class="chart" role="img">'
    )
    points = [p for values in series.values() for p in values]
    if not points:
        return (
            f'{open_tag}<text x="{width // 2}" y="{height // 2}" class="chart-empty" '
            f'text-anchor="middle">No data</text></svg>'
        )
    t_min = min(t for t, _ in points).timestamp()
    t_max = max(t for t, _ in points).timestamp()
    y_max = max(max(v for _, v in points), 1e-9)
    plot_w = width - PAD_LEFT - PAD_RIGHT
    plot_h = height - PAD_TOP - PAD_BOTTOM

    def x(t: datetime) -> float:
        span = t_max - t_min
        return PAD_LEFT + (plot_w * (t.timestamp() - t_min) / span if span else plot_w / 2)

    def y(v: float) -> float:
        return PAD_TOP + plot_h * (1 - v / y_max)

    parts = [open_tag]
    bottom = PAD_TOP + plot_h
    parts.append(
        f'<line x1="{PAD_LEFT}" y1="{bottom}" x2="{width - PAD_RIGHT}" y2="{bottom}" '
        f'class="chart-axis"/>'
    )
    parts.append(
        f'<text x="{PAD_LEFT - 6}" y="{PAD_TOP + 4}" class="chart-label" text-anchor="end">'
        f"{escape(_num(y_max, unit))}</text>"
    )
    parts.append(
        f'<text x="{PAD_LEFT - 6}" y="{bottom}" class="chart-label" text-anchor="end">'
        f"{escape(_num(0, unit))}</text>"
    )
    first, last = min(t for t, _ in points), max(t for t, _ in points)
    parts.append(
        f'<text x="{PAD_LEFT}" y="{height - 6}" class="chart-label">{first:%Y-%m-%d %H:%M}</text>'
    )
    parts.append(
        f'<text x="{width - PAD_RIGHT}" y="{height - 6}" class="chart-label" '
        f'text-anchor="end">{last:%Y-%m-%d %H:%M} UTC</text>'
    )
    for i, (name, values) in enumerate(series.items()):
        if not values:
            continue
        coords = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in sorted(values))
        parts.append(
            f'<g class="chart-series series-{i % 4}"><title>{escape(name)}</title>'
            f'<polyline points="{coords}" fill="none"/></g>'
        )
    parts.append("</svg>")
    return "".join(parts)
