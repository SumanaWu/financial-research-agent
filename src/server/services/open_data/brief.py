"""What a decision about one stock starts from, collected by the program: one
sentence a fact, each with its figure's period, unit and source, ready for a
team's board. No model reads or writes any of it."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

from src.server.services.open_data import alpaca, checks, sec
from src.server.services.open_data.source import SourceError


def _yi(value: float) -> str:
    return f"{value / 1e8:,.2f} 亿美元"


def _fact(text: str, source: str, **more: Any) -> dict[str, Any]:
    return {"text": text, "sources": [source], **{k: v for k, v in more.items() if v is not None}}


def _statement_facts(symbol: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The last quarter beside the same one a year before, and the last four together."""
    out = []
    if not rows:
        return out
    last = rows[-1]
    before = next((r for r in rows[:-1] if 350 <= (date.fromisoformat(last["period_end"]) - date.fromisoformat(r["period_end"])).days <= 380), None)
    label, source = f"{last['fiscal_label']}（截至 {last['period_end']}）", last["source_url"]
    if last.get("currency") not in (None, "USD"):
        return out
    for metric, name in (("revenue", "营收"), ("operating_income", "营业利润"), ("net_income", "归母净利润"), ("free_cashflow", "自由现金流")):
        value, was = last.get(metric), (before or {}).get(metric)
        if value is None:
            continue
        grown = f"，上年同期 {_yi(was)}，同比 {value / was - 1:+.1%}" if was and was > 0 else ""
        out.append(_fact(f"{symbol} {label}{name} {_yi(value)}{grown}", source, entity=symbol, metric=name, period=last["fiscal_label"], value=value, unit="USD"))
    for metric, name in (("gross_margin", "毛利率"), ("operating_margin", "营业利润率")):
        value, was = last.get(metric), (before or {}).get(metric)
        if value is not None:
            out.append(_fact(f"{symbol} {label}{name} {value:.1%}" + (f"，上年同期 {was:.1%}" if was is not None else ""), source, entity=symbol, metric=name, period=last["fiscal_label"], value=round(value * 100, 2), unit="%"))
    year = rows[-4:]
    if len(year) == 4 and all(r.get("net_income") is not None and r.get("revenue") is not None for r in year):
        for metric, name in (("revenue", "营收"), ("net_income", "归母净利润")):
            total = sum(r[metric] for r in year)
            out.append(_fact(f"{symbol} 最近四个季度（截至 {last['period_end']}）合计{name} {_yi(total)}", source, entity=symbol, metric=f"四季合计{name}", period=f"TTM {last['period_end']}", value=total, unit="USD"))
    return out


async def decision_brief(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    symbol = checks._symbol(args.get("symbol"))
    if not alpaca.is_us_symbol(symbol):
        raise SourceError("invalid_argument", "symbol must be a US stock or ETF")
    today = date.today()

    async def account() -> dict[str, Any] | None:
        from src.server.services.sim_account import view

        return await view.snapshot(user_id) if user_id else None

    year_ago = (today - timedelta(days=365)).isoformat()
    quotes, statements, events, risk, year, after, book = await asyncio.gather(
        alpaca.quotes({"symbols": [symbol, checks.BENCHMARK]}, user_id),
        sec.financials({"symbols": [symbol], "period": "quarter", "count": 6}, user_id),
        sec.events({"symbols": [symbol], "since": (today - timedelta(days=120)).isoformat(), "kinds": ["event", "report"]}, user_id),
        checks.portfolio_risk({"holdings": [{"symbol": symbol, "value": 1}]}, user_id),
        checks.event_study({"symbol": symbol, "event": "dates", "dates": [year_ago], "horizons": [240], "years": 2}, user_id),
        checks.event_study({"symbol": symbol, "event": "earnings", "horizons": [20, 60], "years": 8}, user_id),
        account(), return_exceptions=True,
    )
    parts = {"报价": quotes, "财报": statements, "申报": events, "风险": risk, "一年表现": year, "历史基准": after, "模拟账户": book}
    for error in parts.values():
        if isinstance(error, BaseException) and not isinstance(error, SourceError):
            raise error
    # A fund files none, which is not a failure to look.
    gaps = [f"{name}：{'SEC 没有它的财务报表，基金就是这样' if 'HTTP 404' in error.detail else error.detail}" for name, error in parts.items() if isinstance(error, SourceError)]
    if isinstance(quotes, SourceError):
        raise quotes
    facts = []
    for q in quotes["data"]:
        facts.append(_fact(f"{q['symbol']} 最新成交价 {q['price']} 美元（{q['as_of'][:16].replace('T', ' ')} UTC，{q['venue']}），较前一交易日收盘 {q['change_percent']:+.2f}%", "Alpaca 行情", entity=q["symbol"], metric="最新成交价", period=q["as_of"][:10], value=q["price"], unit="USD"))
    price = next((q["price"] for q in quotes["data"] if q["symbol"] == symbol), None)
    if not isinstance(statements, SourceError):
        facts += _statement_facts(symbol, statements["data"])
    if not isinstance(events, SourceError):
        for e in events["data"][-8:]:
            facts.append(_fact(f"{symbol} 于 {e['filed']} 提交 {e['form']}" + (f"：{'；'.join(e['items'])}" if e.get("items") else ""), e["url"], entity=symbol))
    if not isinstance(risk, SourceError):
        facts.append(_fact(
            f"{symbol} 在 {risk['from']} 到 {risk['to']} 的年化波动率 {risk['volatility']:.1%}（SPY {risk['benchmark_volatility']:.1%}），对 SPY 的贝塔 {risk['beta']:.2f}，最大回撤 {abs(risk['max_drawdown']):.1%}（SPY {abs(risk['benchmark_max_drawdown']):.1%}）",
            "日线行情，程序计算", entity=symbol, metric="波动与回撤",
        ))
    if not isinstance(year, SourceError) and year["data"] and "return_240d" in year["data"][-1]:
        r = year["data"][-1]
        facts.append(_fact(f"{symbol} 从 {r['date']} 起 240 个交易日的涨幅 {r['return_240d']:+.1%}，比同期 SPY {'高' if r['excess_240d'] >= 0 else '低'} {abs(r['excess_240d']) * 100:.1f} 个百分点（不含分红）", "日线行情，程序计算", entity=symbol, metric="一年相对表现"))
    if not isinstance(after, SourceError) and after["summary"].get("60d"):
        s = after["summary"]["60d"]
        facts.append(_fact(f"{symbol} 过去 {s['cases']} 次公布业绩后 60 个交易日，跑赢 SPY 的占 {s['beat_benchmark']:.0%}，超额收益中位数 {s['median_excess']:+.1%}{'；次数少，只作参考' if s['cases'] < checks.FEW else ''}", "日线行情和 SEC 业绩公告日期，程序计算", entity=symbol, metric="业绩后表现"))
    held = None
    if isinstance(book, dict):
        held = next((h for h in book["holdings"] if h["symbol"] == alpaca.spelled(symbol)), None)
        facts.append(_fact(
            f"模拟账户净值 {book['equity']:,.2f} 美元，现金占 {book['room']['cash']['used']:.1%}；" + (
                f"持有 {symbol} {held['quantity']:g} 股，占 {held['weight']:.1%}，成本 {held['average_cost']} 美元，浮动盈亏 {held['gain_pct']:+.1%}" if held else f"没有持有 {symbol}"),
            "模拟账户", entity="模拟账户",
        ))
    reported = [e["filed"] for e in events["data"] if e["kind"] == "report"] if not isinstance(events, SourceError) else []
    # The next report comes about a quarter after the last; a decision without
    # one in sight is judged again in 90 days.
    following = date.fromisoformat(reported[-1]) + timedelta(days=98) if reported else today + timedelta(days=90)
    return {
        "data": facts, "symbol": symbol, "price": price, "held": held, "gaps": gaps, "review_on": max(following, today + timedelta(days=30)).isoformat(),
        "account": {"cash": book["cash"], "equity": book["equity"], "limits": {k: book["settings"][k] for k in ("max_position", "min_cash")}} if isinstance(book, dict) else None,
    }
