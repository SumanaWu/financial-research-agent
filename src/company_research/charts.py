"""The report's figures and icons, as plain HTML, CSS and SVG.

No script and no outside file: a report opens the same offline, in the app and
on paper. Positions are percentages, so a figure fits any width while its text
keeps its size. A figure only draws values the report's tables hold (the price
line excepted, which names its source), and a missing value is a gap, never a
guess.
"""

import html
import math

esc = html.escape

# Pixel icons on a 9 by 9 grid, one per section.
ICONS = {
    "focus": "...###...|..#...#..|.#.....#.|#...#...#|#..###..#|#...#...#|.#.....#.|..#...#..|...###...",
    "summary": "#########|.........|#######..|.........|#########|.........|#####....|.........|.........",
    "judgments": "##.......|#######..|########.|#######..|##.......|#........|#........|#........|#........",
    "changes": ".....#...|.....##..|########.|.....##..|...#.#...|..##.....|.########|..##.....|...#.....",
    "business": "..#####..|..#.#.#..|..#####..|..#.#.#..|..#######|..#.#.#.#|..#######|###.###.#|#########",
    "trends": "#........|#.......#|#......#.|#.....#..|#.#..#...|##.##....|#........|#........|#########",
    "peers": "......##.|......##.|...##.##.|...##.##.|...##.##.|##.##.##.|##.##.##.|##.##.##.|#########",
    "valuation": "#####....|#....#...|#.#...#..|#......#.|#.......#|.#.....#.|..#...#..|...#.#...|....#....",
    "risks": "....#....|...#.#...|...#.#...|..#.#.#..|..#.#.#..|.#..#..#.|.#.....#.|#...#...#|#########",
    "annual": ".#.....#.|#########|#.......#|#########|#.......#|#.##.##.#|#.......#|#.##....#|#########",
    "quarters": "####.####|#..#.#..#|#..#.#..#|####.####|.........|####.####|#..#.#..#|#..#.#..#|####.####",
    "adjustments": "..#......|..#......|#####....|..#......|..#....#.|......#..|.....#...|....#####|.........",
    "quality": "#########|#.......#|#......##|#.....#.#|##...#..#|#.#.#...#|#..#....#|#.......#|#########",
    "calculations": "#######..|.#.......|..#......|...#.....|....#....|...#.....|..#......|.#.......|#######..",
    "reading": "..####...|.#....#..|#..##..#.|#.#..#.#.|#.#..#.#.|#..##..#.|.#....##.|..####.##|........#",
    "counter": "....#....|#########|.#..#..#.|#.#.#.#.#|#.#.#.#.#|###.#.###|....#....|....#....|..#####..",
    "gaps": "##.##.##.|#.......#|.........|#.......#|#.......#|.........|#.......#|#.......#|.##.##.##",
    "sources": "######...|#....##..|#....###.|#......#.|#.####.#.|#......#.|#.####.#.|#......#.|########.",
}


def icon(name):
    rows = ICONS.get(name)
    if not rows:
        return ""
    path = "".join(f"M{x} {y}h1v1h-1z" for y, row in enumerate(rows.split("|")) for x, cell in enumerate(row) if cell == "#")
    return f'<svg class="px" viewBox="0 0 9 9" aria-hidden="true"><path d="{path}"/></svg>'


def _ticks(low, high, count=3):
    """Round axis values that enclose [low, high]."""
    span = (high - low) or abs(high) or 1
    raw = span / count
    size = 10 ** math.floor(math.log10(raw))
    step = next(m * size for m in (1, 2, 2.5, 5, 10) if m * size >= raw * 0.999)
    first, last = math.floor(low / step + 1e-9), math.ceil(high / step - 1e-9)
    return [round(i * step, 10) for i in range(first, max(last, first + 1) + 1)]


def _tick_text(value, step, unit):
    digits = max(0, -math.floor(math.log10(step) + 1e-9)) if step < 1 else (1 if step % 1 else 0)
    return f"{value:,.{digits}f}{unit}"


def _figure(title, note, body, legend=(), wide=False):
    keys = "".join(f'<span class="key s{slot}">{esc(name)}</span>' for name, slot in legend)
    return (
        f'<figure class="fig{" wide" if wide else ""}"><figcaption><b class="fign"></b>{esc(title)}<small>{esc(note)}</small></figcaption>'
        + (f'<div class="legend">{keys}</div>' if keys else "")
        + body + "</figure>"
    )


def _frame(ticks, unit):
    """The grid lines and their labels; returns (html, value -> percent)."""
    low, high = ticks[0], ticks[-1]
    step = ticks[1] - ticks[0]

    def at(value):
        return (value - low) / (high - low) * 100

    lines = "".join(f'<i class="grid{" zero" if t == 0 and low < 0 else ""}" style="bottom:{at(t):.2f}%"><span>{_tick_text(t, step, unit)}</span></i>' for t in ticks)
    return lines, at


def _bands(labels, tips, centers, width):
    """Invisible columns that show the values of a period on hover."""
    out = ""
    for label, tip, x in zip(labels, tips, centers):
        side = " l" if x > 60 else ""
        rows = "".join(f'<span class="row{f" s{slot}" if slot else ""}">{esc(name)}<b>{esc(value)}</b></span>' for name, value, slot in tip)
        out += f'<div class="band{side}" style="left:{x - width / 2:.2f}%;width:{width:.2f}%"><span class="tip"><b>{esc(label)}</b>{rows}</span></div>'
    return out


def _axis(labels, centers):
    if len(labels) > 10 and all(labels):  # every other one, counted back from the latest
        labels = [label if (len(labels) - 1 - i) % 2 == 0 else "" for i, label in enumerate(labels)]
    return '<div class="xaxis">' + "".join(f'<span style="left:{x:.2f}%">{esc(label)}</span>' for label, x in zip(labels, centers) if label) + "</div>"


def columns(title, note, labels, values, *, unit="", name="", show=None):
    """One amount per period as pixel columns; the last one carries its value."""
    known = [v for v in values if v is not None]
    if len(known) < 2:
        return ""
    show = show or (lambda v: f"{v:,.1f}{unit}")
    ticks = _ticks(min(0, *known), max(0, *known))
    grid, at = _frame(ticks, "")
    slot = 100 / len(values)
    centers = [slot * (i + 0.5) for i in range(len(values))]
    zero, bars = at(0), ""
    for i, (x, value) in enumerate(zip(centers, values)):
        if value is None:
            continue
        low, high = sorted((zero, at(value)))
        label = f"<b>{esc(show(value))}</b>" if i in (0, len(values) - 1) else ""
        bars += f'<div class="col{" neg" if value < 0 else ""}{" last" if i == len(values) - 1 else ""}" style="left:{x:.2f}%;width:min(24px,{slot * 0.7:.1f}%);bottom:{low:.2f}%;height:{high - low:.2f}%">{label}</div>'
    tips = [[(name or title, "—" if v is None else show(v), 1)] for v in values]
    summary = f"{title}：{labels[0]} {show(values[0]) if values[0] is not None else '—'}，{labels[-1]} {show(values[-1]) if values[-1] is not None else '—'}"
    return _figure(title, note, f'<div class="plot" role="img" aria-label="{esc(summary, quote=True)}">{grid}{bars}{_bands(labels, tips, centers, slot)}</div>{_axis(labels, centers)}')


def lines(title, note, labels, series, *, unit="", show=None, axis=None, zero=False):
    """One line per series over shared periods: ``series`` is [(name, values, slot)].

    A gap in the values is a gap in the line. ``axis`` are the labels under the
    plot when not every period should have one.
    """
    series = [(name, values, slot) for name, values, slot in series if sum(v is not None for v in values) >= 2]
    if not series:
        return ""
    show = show or (lambda v: f"{v:,.1f}{unit}")
    known = [v for _, values, _ in series for v in values if v is not None]
    low, high = min(known), max(known)
    ticks = _ticks(min(0, low) if zero or low < 0 else low, max(0, high) if high < 0 else high)
    grid, at = _frame(ticks, unit)
    slot_width = 100 / len(labels)
    centers = [slot_width * (i + 0.5) for i in range(len(labels))]
    paths = points = ""
    for _, values, slot in series:
        run = []
        for x, value in [*zip(centers, values), (0, None)]:
            if value is not None:
                run.append(f"{x:.2f},{100 - at(value):.2f}")
                continue
            if len(run) > 1:
                paths += f'<polyline class="s{slot}" points="{" ".join(run)}"/>'
            run = []
        last = max(i for i, v in enumerate(values) if v is not None)
        points += "".join(
            f'<i class="pt s{slot}{" last" if i == last else ""}" style="left:{x:.2f}%;bottom:{at(v):.2f}%"></i>'
            for i, (x, v) in enumerate(zip(centers, values)) if v is not None
        )
    tips = [[(name, "—" if values[i] is None else show(values[i]), slot) for name, values, slot in series] for i in range(len(labels))]
    summary = f"{title}：" + "；".join(
        f"{name}从{show(next(v for v in values if v is not None))}到{show(next(v for v in reversed(values) if v is not None))}" for name, values, _ in series
    )
    legend = [(name, slot) for name, _, slot in series] if len(series) > 1 else ()
    return _figure(
        title, note,
        f'<div class="plot" role="img" aria-label="{esc(summary, quote=True)}">{grid}<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">{paths}</svg>{points}{_bands(labels, tips, centers, slot_width)}</div>{_axis(axis or labels, centers)}',
        legend,
    )


def ranked(title, note, rows, *, show):
    """One measure across companies: ``rows`` is [(name, value, is the company itself)]."""
    known = [v for _, v, _ in rows if v is not None]
    if len(known) < 2:
        return ""
    low, high = min(0, *known), max(0, *known)
    span = (high - low) or 1
    zero = -low / span * 100
    out = ""
    for name, value, own in rows:
        bar = '<em>—</em>'
        if value is not None:
            left, right = sorted((zero, (value - low) / span * 100))
            bar = f'<i style="left:{left:.2f}%;width:{right - left:.2f}%"></i>'
        out += f'<li class="{"own" if own else ""}"><span>{esc(name)}</span><div>{bar}</div><b>{esc(show(value)) if value is not None else ""}</b></li>'
    return _figure(title, note, f'<ol class="ranked">{out}</ol>')


def price_line(history, marks, *, note):
    """Month-end closes as a pixel skyline; ``marks`` is [(date, text)] of the valuation dates."""
    if len(history) < 6:
        return ""
    closes = [close for _, close in history]
    ticks = _ticks(0, max(closes))
    grid, at = _frame(ticks, "")
    slot = 100 / len(history)
    centers = [slot * (i + 0.5) for i in range(len(history))]
    area = f"0,100 0,{100 - at(closes[0]):.2f} " + " ".join(f"{x:.2f},{100 - at(c):.2f}" for x, c in zip(centers, closes)) + f" 100,{100 - at(closes[-1]):.2f} 100,100"
    line = " ".join(f"{x:.2f},{100 - at(c):.2f}" for x, c in zip(centers, closes))
    said = {}
    for day, text in marks:
        month = next((i for i, (d, _) in enumerate(history) if d[:7] == day[:7]), None)
        if month is not None:
            said[month] = text
    points = "".join(f'<i class="pt mark" style="left:{centers[i]:.2f}%;bottom:{at(closes[i]):.2f}%"></i>' for i in said)
    tips = [[("收盘价", f"{c:,.2f}", 1), *([("估值", said[i], 0)] if i in said else [])] for i, (_, c) in enumerate(history)]
    axis = [d[:4] if i == 0 and d[5:7] < "10" or d[5:7] == "01" else "" for i, (d, _) in enumerate(history)]
    peak, trough = max(history, key=lambda h: h[1]), min(history, key=lambda h: h[1])
    summary = f"股价从 {history[0][0]} 的 {closes[0]:,.2f} 美元到 {history[-1][0]} 的 {closes[-1]:,.2f} 美元，月末最高 {peak[1]:,.2f}，最低 {trough[1]:,.2f}"
    body = (
        f'<div class="plot price" role="img" aria-label="{esc(summary, quote=True)}">{grid}'
        f'<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><polygon class="wash" points="{area}"/></svg><div class="screen"></div>'
        f'<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><polyline class="s1" points="{line}"/></svg>'
        f'{points}{_bands([d for d, _ in history], tips, centers, slot)}</div>{_axis(axis, centers)}'
    )
    return _figure("股价", note, body, wide=True)


# Figures number themselves in reading order, whichever of them a company has.
STYLE = """
.px{width:18px;height:18px;flex:none;fill:currentColor;shape-rendering:crispEdges}
main{counter-reset:fig}.figs{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:28px 36px;margin:8px 0 28px}
.fig{margin:0;min-width:0;break-inside:avoid;counter-increment:fig}.fig.wide{margin:8px 0 28px}
figcaption{font-size:14px;font-weight:600;line-height:1.5}figcaption small{font-weight:400;font-size:12px;color:var(--muted);margin-left:8px}
.fign::before{content:"图 " counter(fig);font:600 12px var(--mono);color:var(--muted);margin-right:8px}
.legend{display:flex;flex-wrap:wrap;gap:2px 16px;font-size:12px;color:var(--muted);margin-top:4px}
.key::before,.tip .row[class*=" s"]::before{content:"";display:inline-block;width:8px;height:8px;background:var(--c);margin-right:6px}
.s1{--c:var(--s1)}.s2{--c:var(--s2)}.s3{--c:var(--s3)}
.plot{position:relative;height:168px;margin:16px 0 0 44px}.plot.price{height:200px}
.grid{position:absolute;left:0;right:0;border-top:1px solid var(--rule)}.grid.zero{border-color:var(--muted)}
.grid span{position:absolute;right:calc(100% + 8px);top:-8px;font:400 11px/16px var(--mono);color:var(--muted);white-space:nowrap}
.plot svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.plot polyline{fill:none;stroke:var(--c);stroke-width:2;stroke-linejoin:round;vector-effect:non-scaling-stroke}.wash{fill:var(--s1);opacity:.28}
.screen{position:absolute;inset:0;background-image:linear-gradient(var(--page) 1px,transparent 1px),linear-gradient(90deg,var(--page) 1px,transparent 1px);background-size:5px 5px;background-position:left bottom}
.pt{position:absolute;width:6px;height:6px;margin:0 0 -3px -3px;background:var(--c);box-shadow:0 0 0 2px var(--page)}.pt.last{width:8px;height:8px;margin:0 0 -4px -4px}
.pt.mark{--c:var(--amber);width:8px;height:8px;margin:0 0 -4px -4px}
.col{position:absolute;transform:translateX(-50%);background-color:var(--s1);background-image:linear-gradient(var(--page) 1px,transparent 1px),linear-gradient(90deg,var(--page) 1px,transparent 1px);background-size:5px 5px;background-position:left bottom;opacity:.72}
.col.last{opacity:1}.col b{position:absolute;bottom:calc(100% + 4px);left:50%;transform:translateX(-50%);font:600 12px var(--mono);color:var(--ink);white-space:nowrap}.col.neg b{bottom:auto;top:calc(100% + 4px)}
.xaxis{position:relative;height:18px;margin:6px 0 0 44px;font:400 11px/16px var(--mono);color:var(--muted)}.xaxis span{position:absolute;transform:translateX(-50%);white-space:nowrap}
.band{position:absolute;top:0;bottom:0}.tip{display:none;position:absolute;z-index:6;top:4px;left:calc(50% + 10px);background:var(--raised);border:1px solid var(--edge);padding:6px 10px;font-size:12px;line-height:1.6;white-space:nowrap;pointer-events:none}
.band.l .tip{left:auto;right:calc(50% + 10px)}.tip>b{display:block;font:600 11px var(--mono);color:var(--muted)}.tip .row{display:flex;align-items:center}.tip .row b{margin-left:auto;padding-left:14px;font-family:var(--mono)}
.band:hover::before{content:"";position:absolute;left:50%;top:0;bottom:0;border-left:1px solid var(--muted)}.band:hover .tip{display:block}
.ranked{list-style:none;margin:12px 0 0;padding:0}.ranked li{display:grid;grid-template-columns:minmax(0,9em) 1fr 4.6em;overflow-wrap:normal;gap:10px;align-items:center;font-size:12px;line-height:1.35;padding:5px 0;color:var(--muted)}
.ranked div{position:relative;height:14px}.ranked i{position:absolute;top:0;bottom:0;background-color:var(--quiet);background-image:linear-gradient(var(--page) 1px,transparent 1px),linear-gradient(90deg,var(--page) 1px,transparent 1px);background-size:5px 5px}
.ranked b{font:500 12px var(--mono);text-align:right}.ranked .own{color:var(--ink)}.ranked .own span{font-weight:600}.ranked .own i{background-color:var(--s1)}.ranked em{font-style:normal}
@media print{.plot,.col,.ranked i,.pt,.key::before,.screen{print-color-adjust:exact;-webkit-print-color-adjust:exact}.tip{display:none!important}.figs{grid-template-columns:1fr 1fr}}
@media(forced-colors:active){.col,.ranked i,.pt,.key::before{forced-color-adjust:none}}
"""
