"""Evidence briefs: what each analyst needs to read, chosen by the program.

An analyst given only the research folder's path opens files one by one, and
each sees a different slice of the evidence. So ``prepare`` writes ``briefs/``:

- ``common.md`` — scope, the annual, quarterly, valuation and peer tables with
  every number's citable ID, and the filing list. Identical for every analyst,
  so it also forms a stable prompt-cache prefix.
- ``<task>.md`` — the evidence paragraphs one task needs, chosen by fixed,
  reproducible rules (newest filings first, paragraphs that match the research
  focus ahead), with their IDs, then the list of everything left out and the
  IDs the task may cite.

The selection is deterministic: the same folder always gives the same briefs.
Nothing here calls a model or the network.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

# Per-task paragraph text budget. Set wide: completeness first. What does not
# fit is listed at the end of the brief so the analyst can open it.
BRIEF_CHARS = 120_000
COMMON_FILE = "common.md"

BASE_METRICS = (
    ("revenue", "收入"),
    ("net_income", "归母净利润"),  # the filing's NetIncomeLoss: what minority holders own is out of it
    ("operating_cashflow", "经营现金流"),
    ("capex", "资本开支"),
    ("assets", "总资产"),
    ("liabilities", "总负债"),
    ("equity", "股东权益"),
    ("operating_income", "营业利润"),
    ("d_and_a", "折旧摊销"),
    ("cash", "现金及短期投资"),
    ("debt", "债务"),
    # The cash line also holds shares withheld for staff taxes and shares bought
    # for staff plans; a filer can report it and say it bought nothing back.
    ("buybacks", "买入本公司股票的现金（可能是员工股票代扣税或员工持股计划买入，是不是公司回购以申报原文为准）"),
    ("dividends", "分红"),
    ("sbc", "股权激励"),
)
DERIVED = (
    ("revenue_growth", "收入增长率", ("revenue",), "本期收入 / 上期收入 − 1"),
    ("net_margin", "净利率", ("net_income", "revenue"), "归母净利润 / 收入"),
    ("free_cashflow", "自由现金流", ("operating_cashflow", "capex"), "经营现金流 − 资本开支"),
    ("cash_conversion", "现金转换率", ("operating_cashflow", "net_income"), "经营现金流 / 净利润"),
    ("debt_ratio", "资产负债率", ("liabilities", "assets"), "总负债 / 总资产"),
    ("gross_profit", "毛利润", ("gross_profit", "revenue", "cost_of_revenue"), "申报的毛利润，没有时为收入 − 营业成本"),
    ("gross_margin", "毛利率", ("gross_profit", "revenue", "cost_of_revenue"), "毛利润 / 收入"),
    ("operating_margin", "营业利润率", ("operating_income", "revenue"), "营业利润 / 收入"),
    ("ebitda", "EBITDA", ("operating_income", "d_and_a"), "营业利润 + 折旧摊销"),
    ("debt_total", "债务合计", ("debt", "debt_current", "short_borrowings", "other_short_borrowings"), "长期债务 + 一年内到期部分 + 短期借款"),
    ("net_debt", "净债务", ("debt", "debt_current", "short_borrowings", "other_short_borrowings", "cash", "short_investments"), "债务 − 现金及短期投资"),
    ("roe", "ROE", ("net_income", "equity"), "净利润 / 期末股东权益"),
    ("payout_of_fcf", "回购加分红占自由现金流", ("buybacks", "dividends", "operating_cashflow", "capex"), "买入本公司股票的现金 + 分红，再除以自由现金流；不是分红单独占比"),
    ("sbc_ratio", "股权激励占收入", ("sbc", "revenue"), "股权激励 / 收入"),
)
RATIOS = {
    "revenue_growth", "net_margin", "cash_conversion", "debt_ratio", "fcf_yield",
    "gross_margin", "operating_margin", "roe", "payout_of_fcf", "sbc_ratio",
    "efficiency_ratio", "loan_to_deposit", "provision_ratio", "roa", "loss_ratio",
}
# Line items and measures shown only for the kind of company they fit
# (core.INDUSTRY_METRICS and INDUSTRY_MEASURES pick which).
INDUSTRY_LINE_ITEMS = {
    "net_interest_income": "净利息收入",
    "noninterest_income": "非利息收入",
    "noninterest_expense": "非利息支出",
    "provision": "信贷损失拨备",
    "deposits": "存款（期末）",
    "loans": "贷款（期末，扣除拨备前）",
    "premiums": "已赚保费",
    "claims": "赔付及给付",
}
INDUSTRY_DERIVED = {
    "net_revenue": ("净收入", ("net_interest_income", "noninterest_income"), "净利息收入 + 非利息收入"),
    "efficiency_ratio": ("效率比", ("noninterest_expense", "revenue"), "非利息支出 / 净收入"),
    "loan_to_deposit": ("贷存比", ("loans", "deposits"), "期末贷款 / 期末存款"),
    "provision_ratio": ("拨备占贷款", ("provision", "loans"), "信贷损失拨备 / 期末贷款"),
    "roa": ("ROA", ("net_income", "assets"), "净利润 / 期末总资产"),
    "loss_ratio": ("赔付率", ("claims", "premiums"), "赔付及给付 / 已赚保费"),
}

# Paragraphs in the MD&A that describe segments, products and markets.
_BUSINESS_WORDS = re.compile(
    r"\b(segment|segments|product|products|services|geograph\w*|region\w*|customer\w*|market share|subscription\w*)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9&\-]{2,}")
_STOP = {"the", "and", "for", "with", "can", "will", "from", "that", "this", "its", "are", "was", "has"}


def _load(root: Path, name: str, default=None):
    path = root / name
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default
    except (OSError, ValueError):
        return default


def money(value) -> str:
    """An amount in 亿 of the reporting currency (亿美元 for USD), two decimals."""
    from .core import hundred_millions, money_unit

    if value is None:
        return "—"
    return f"{hundred_millions(value)} {money_unit()}"


def number(key, value) -> str:
    if value is None:
        return "—"
    if key in RATIOS:
        return f"{value:.2%}"
    return money(value)


# Chinese finance words and the English words SEC filings use for them.
TERMS = {
    "服务": ["services"],
    "毛利": ["gross margin", "gross profit"],
    "营收": ["net sales", "revenue"],
    "收入": ["net sales", "revenue"],
    "销售": ["net sales", "sales"],
    "利润": ["income", "profit"],
    "净利": ["net income"],
    "营业利润": ["operating income"],
    "现金流": ["cash flow", "cash generated"],
    "自由现金流": ["free cash flow", "capital expenditures"],
    "资本开支": ["capital expenditures", "property, plant and equipment"],
    "回购": ["repurchase", "buyback"],
    "分红": ["dividend"],
    "股息": ["dividend"],
    "负债": ["debt", "liabilities"],
    "债务": ["debt", "notes", "commercial paper"],
    "借款": ["debt", "borrowings"],
    "风险": ["risk"],
    "竞争": ["competition", "competitive"],
    "关税": ["tariff", "trade"],
    "供应链": ["supply chain", "suppliers", "manufacturing"],
    "汇率": ["foreign currency", "exchange rate"],
    "中国": ["china", "greater china"],
    "大中华": ["greater china"],
    "欧洲": ["europe"],
    "日本": ["japan"],
    "美洲": ["americas"],
    "地区": ["geographic", "region", "segment"],
    "分部": ["segment"],
    "产品": ["products"],
    "研发": ["research and development"],
    "费用": ["operating expenses", "expenses"],
    "税": ["tax"],
    "诉讼": ["litigation", "legal proceedings"],
    "监管": ["regulat"],
    "广告": ["advertising"],
    "订阅": ["subscription"],
    "云": ["cloud"],
    "数据中心": ["data center"],
    "人工智能": ["artificial intelligence", " ai "],
    "库存": ["inventor"],
    "员工": ["employees", "headcount"],
    "股权激励": ["share-based compensation", "stock-based compensation"],
    "利率": ["interest rate"],
    "存款": ["deposits"],
    "贷款": ["loans"],
}


def focus_terms(question: str | None) -> list[str]:
    """English terms to look for: the question's own Latin words plus mapped Chinese ones."""
    question = question or ""
    terms = {w.lower() for w in _WORD.findall(question) if w.lower() not in _STOP}
    for word, english in TERMS.items():
        if word in question:
            terms.update(english)
    return sorted(terms)


def filing_label(source: dict) -> str:
    from .core import fiscal_year

    form = source.get("form") or ""
    report = source.get("reportDate") or source.get("report_date") or ""
    accepted = (source.get("acceptanceDateTime") or source.get("filingDate") or "")[:10]
    if form.startswith(("10-K", "20-F", "40-F")):
        kind = (f"{fiscal_year(report)} 财年年报" if report else "年报") + (f"（{form.split('/')[0]}）" if not form.startswith("10-K") else "")
    elif form.startswith("10-Q"):
        kind = f"季报（截至 {report}）" if report else "季报"
    elif form.startswith("8-K"):
        kind = f"业绩新闻稿（{report}）" if report else "业绩新闻稿"
    else:
        kind = form or "申报文件"
    return f"{kind}，{form}，{accepted} 提交" if accepted else f"{kind}，{form}"


# --- common brief -----------------------------------------------------------


def _source_ids(observations, metric, end):
    return [o["source_id"] for o in observations if o["metric"] == metric and o["end"] == end]


def fiscal_years(metrics, observations) -> dict[str, tuple[str, str | None]]:
    """period end -> (FY label, start date), named as the quarter table names it:
    a June year ending 2024-06-30 is FY2024 in both."""
    from .core import fiscal_year

    out = {}
    for row in metrics or []:
        end = row["period"]
        starts = sorted({o["start"] for o in observations if o["end"] == end and o.get("start")
                         and o["metric"] in ("revenue", "net_income", "operating_cashflow")})
        start = starts[0] if starts else None
        try:
            year = fiscal_year(end, start)
        except ValueError:
            year = end[:4]
        out[end] = (f"FY{year}", start)
    return out


def _own_years(root, metrics, observations) -> str:
    """Where the company names its fiscal years by another number than the brief
    does, the two names side by side: its filings speak in its own."""
    own = _load(root, "snapshot.json", {}).get("fiscal_years") or {}
    pairs = [(end, int(fy[2:]), int(own[end])) for end, (fy, _start) in fiscal_years(metrics, observations).items() if end in own]
    if all(ours == theirs for _end, ours, theirs in pairs):
        return ""
    if len({ours - theirs for _end, ours, theirs in pairs}) != 1:
        return ("这家公司自己的财年叫法和本简报对不上，逐年对应是：" + "；".join(f"截至 {end}，申报原文称 {theirs} 财年，本简报记为 FY{ours}" for end, ours, theirs in pairs)
                + "。写进句子的年份一律用本简报的叫法。")
    end, ours, theirs = pairs[-1]
    return (f"这家公司自己的叫法不同：截至 {end} 的财年，申报原文称 {theirs} 财年，本简报记为 FY{ours}，其余各年同样差 {abs(ours - theirs)} 年。"
            "读原文时按这个对应，写进句子的年份一律用本简报的叫法。")


def cash_label(source_ids) -> str:
    """What the cash row holds: many filers tag no total that includes short-term investments."""
    from .core import RESTRICTED_CASH

    ids = list(source_ids)
    if ids and all(RESTRICTED_CASH in x for x in ids):
        return "现金及等价物（含受限现金，不含短期投资）"
    combined = [("CashCashEquivalentsAndShortTermInvestments" in x) for x in ids]
    if not any(combined):
        return "现金及等价物（不含短期投资）"
    return "现金及短期投资" if all(combined) else "现金（有的期间含短期投资，见申报）"


def annual_table(metrics, observations, kind: str = "general") -> tuple[list[str], set[str]]:
    from .core import DEBT_WITHOUT_CURRENT, INDUSTRY_MEASURES, INDUSTRY_METRICS, INDUSTRY_NOT_APPLICABLE, measure_inputs

    lines, ids = [], set()
    if not metrics:
        return ["（研究区间内没有年度数据）"], ids
    skip = set(INDUSTRY_NOT_APPLICABLE.get(kind, ()))
    extra_items = [(k, INDUSTRY_LINE_ITEMS[k]) for k in INDUSTRY_METRICS.get(kind, ())]
    extra_derived = [(k, *INDUSTRY_DERIVED[k]) for k in INDUSTRY_MEASURES.get(kind, ()) if k in INDUSTRY_DERIVED]
    years = fiscal_years(metrics, observations)
    from .check import fact_aliases

    aliases = fact_aliases(observations, metrics, [])

    # One line per measure, the years side by side: figures of two years are
    # compared far more often than two measures of one year.
    periods = [row["period"] for row in metrics]
    named = [years.get(p, (p[:4], None)) for p in periods]
    lines.append("各财年：" + "；".join(f"{fy} = {start or '?'}~{end}" for (fy, start), end in zip(named, periods, strict=True)))
    lines.append("")
    # What the filing itself calls the line, where its statements were read: the
    # name here is the program's, and the company's line may hold something else.
    named_lines = any("line" in o for o in observations)
    lines.append("| 指标 | " + " | ".join(fy for fy, _ in named) + (" | 公司报表上的行名（含义以它为准）" if named_lines else "") + " | 引用 ID（<财年> 换成列名） |")
    lines.append("| --- |" + " --- |" * (len(named) + 1 + named_lines))

    def stated_as(key):
        found = [o["line"] for o in sorted(observations, key=lambda o: o["end"]) if o["metric"] == key and o["end"] in periods and "line" in o]
        return "" if not found else found[-1].replace("|", "/") or "（取自附注，不在正式报表上）"

    def line(kind_of_id, key, label, shown):
        """``shown``: one (text, alias or None, filing IDs) per year, None where nothing is known."""
        if not any(shown):
            return
        cells = []
        for item in shown:
            if item is None:
                cells.append("—")
                continue
            text, alias, refs = item
            ids.update(refs)
            if alias:
                ids.add(alias)
            cells.append(text if alias or not refs else f"{text}〔{', '.join(refs)}〕")
        short = f"{kind_of_id}:{key}:<财年>" if any(item and item[1] for item in shown) else "见各格"
        lines.append(f"| {label} | " + " | ".join(cells) + (f" | {stated_as(key) if kind_of_id == 'fact' else ''}" if named_lines else "") + f" | {short} |")

    for key, label in [*BASE_METRICS, *extra_items]:
        if key in skip:
            continue
        shown = []
        for row, (fy, _start) in zip(metrics, named, strict=True):
            refs = _source_ids(observations, key, row["period"])
            alias = f"fact:{key}:{fy}"
            clean = alias in aliases and set(aliases[alias]["sources"]) == set(refs)
            shown.append((number(key, row.get(key)), alias if clean else None, refs) if row.get(key) is not None or refs else None)
        if key == "cash":
            label = cash_label(ref for item in shown if item for ref in item[2])
        if key == "debt" and all(o["tag"] in DEBT_WITHOUT_CURRENT for o in observations if o["metric"] == key and o["end"] in periods):
            label = "长期债务（不含一年内到期部分）"
        line("fact", key, label, shown)
    for key, label, inputs, formula in [*DERIVED, *extra_derived]:
        if key in skip:
            continue
        shown, bases = [], [row.get(f"{key}_basis") for row in metrics if row.get(key) is not None]
        for index, (row, (fy, _start)) in enumerate(zip(metrics, named, strict=True)):
            if row.get(key) is None:
                shown.append(None)
                continue
            refs = [r for m in measure_inputs(key, row, inputs) for r in _source_ids(observations, m, row["period"])]
            if key == "revenue_growth":
                earlier = periods[index - 1] if index > 0 else max(
                    (o["end"] for o in observations if o["metric"] == "revenue" and o["end"] < row["period"]), default=None)
                refs += _source_ids(observations, "revenue", earlier) if earlier else []
            text = number(key, row[key])
            if len(set(bases)) > 1 and row.get(f"{key}_basis"):
                text += f"（{row[f'{key}_basis']}）"
            if key == "payout_of_fcf":
                text += "".join(f"（没有取到{name}，未计入）" for m, name in (("buybacks", "回购"), ("dividends", "分红")) if row.get(m) is None)
            alias = f"calc:{key}:{fy}"
            shown.append((text, alias if alias in aliases else None, refs))
        line("calc", key, f"{label}（{bases[0] if len(set(bases)) == 1 and bases[0] else formula}）", shown)
    return lines, ids


QUARTER_METRICS = BASE_METRICS[:4]


def quarter_table(series, kind: str = "general") -> tuple[list[str], set[str]]:
    from .core import INDUSTRY_NOT_APPLICABLE

    skip = set(INDUSTRY_NOT_APPLICABLE.get(kind, ()))
    quarters = (series or {}).get("quarters") or []
    lines, ids = [], set()
    if not quarters:
        return ["（研究区间内没有季度数据）"], ids
    from .check import fact_aliases

    aliases = fact_aliases([], [], quarters)
    lines.append("| 财季 | 期间 | 指标 | 单季数值 | 口径 | 引用 ID |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for quarter in quarters:
        for key, label in BASE_METRICS:
            value = (quarter.get("values") or {}).get(key)
            if not value or key in skip:
                continue
            refs = list(value.get("sources") or [])
            ids.update(refs)
            if key == "cash":
                label = cash_label(refs)
            basis = {"reported": "直接披露", "derived": "由累计值相减"}.get(value.get("basis"), value.get("basis") or "")
            short = f"fact:{key}:{str(quarter.get('label') or '').replace(' ', '')}"
            cite = short if short in aliases else ", ".join(refs)
            if short in aliases:
                ids.add(short)
            ytd = f"fact:{key}:{str(quarter.get('label') or '').replace(' Q', 'YTD-Q')}"
            if ytd in aliases:
                ids.add(ytd)
                basis += f"；累计至本季 {money(aliases[ytd]['value'])} 引用 {ytd}"
            lines.append(
                f"| {quarter.get('label')} | {quarter.get('start') or ''}~{quarter.get('end')} | {label} | "
                f"{money(value.get('value'))} | {basis} | {cite} |"
            )
    sums = sorted(k for k in aliases if k.endswith(":sum") and k.split(":")[1] not in skip)
    if sums:
        lines.append("")
        lines.append("单季相加（程序按原始精度相加，只在写“前几个季度合计”时用；有申报累计值时优先引用累计值）：")
        for key in sums:
            ids.add(key)
            lines.append(f"- {key}：{money(aliases[key]['value'])}")
    for note in (series or {}).get("notes") or []:
        lines.append(f"\n说明：{note}")
    return lines, ids


def valuation_table(valuation) -> tuple[list[str], set[str]]:
    rows = (valuation or {}).get("rows") or []
    ids = set()
    if not rows:
        reason = (valuation or {}).get("reason") or "没有截止日前的股价"
        return [f"（没有估值数据：{reason}）"], ids
    lines = [
        f"口径：{valuation.get('method', '')}",
        "",
        "| 行 ID | 时点 | 股价日期 | 收盘价 | 市值 | P/E | P/S | 自由现金流收益率 | EV | EV/EBITDA | 引用 ID |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        refs = list(row.get("sources") or [])
        ids.add(row["id"])
        ids.update(refs)
        pe = "—（利润为负或缺失）" if row.get("pe") is None else f"{row['pe']:.2f}"
        ps = "—" if row.get("ps") is None else f"{row['ps']:.2f}"
        lines.append(
            f"| {row['id']} | {row.get('label')} | {row.get('price_date')} | {row.get('price')} | "
            f"{money(row.get('market_cap'))} | {pe} | {ps} | {number('fcf_yield', row.get('fcf_yield'))} | "
            f"{money(row.get('ev'))} | {'—' if row.get('ev_ebitda') is None else format(row['ev_ebitda'], '.2f')} | {', '.join(refs)} |"
        )
    for price in (valuation or {}).get("prices") or []:
        ids.add(price["id"])
    return lines, ids


def peer_lines(peers) -> tuple[list[str], set[str]]:
    companies = (peers or {}).get("companies") or []
    ids = set()
    if not companies:
        return [], ids
    lines = [
        "| 公司 | 财年截止 | 收入 | 收入增长率 | 毛利率 | 营业利润率 | 净利率 | 自由现金流 | ROE | 资产负债率 | 现金转换率 | P/E | P/S | 引用 ID |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for company in companies:
        name = company.get("name") or f"CIK {company.get('cik')}"
        if company.get("missing"):
            lines.append(f"| {name} | 数据未取到 | | | | | | | | | | | | |")
            continue
        values = company.get("values") or {}
        refs = sorted({r for group in (company.get("sources") or {}).values() for r in group})
        market = company.get("valuation") or {}
        refs += [r for r in market.get("sources") or [] if r not in refs]
        ids.update(refs)
        mark = "（本公司）" if company.get("primary") else ""
        if (company.get("currency") or "USD") != "USD":
            mark += f"（金额为 {company['currency']}，未换算，不能与美元金额直接比较）"
        pe = "—" if market.get("pe") is None else f"{market['pe']:.2f}"
        ps = "—" if market.get("ps") is None else f"{market['ps']:.2f}"
        lines.append(
            f"| {name}{mark} | {company.get('period') or '—'} | {money(values.get('revenue'))} | "
            f"{number('revenue_growth', values.get('revenue_growth'))} | {number('gross_margin', values.get('gross_margin'))} | "
            f"{number('operating_margin', values.get('operating_margin'))} | {number('net_margin', values.get('net_margin'))} | "
            f"{money(values.get('free_cashflow'))} | {number('roe', values.get('roe'))} | {number('debt_ratio', values.get('debt_ratio'))} | "
            f"{number('cash_conversion', values.get('cash_conversion'))} | {pe} | {ps} | {', '.join(refs)} |"
        )
    return lines, ids


def common_brief(root: Path, spec: dict, company: str | None) -> tuple[str, set[str]]:
    observations = _load(root, "observations.json", [])
    metrics = _load(root, "metrics.json", [])
    series = _load(root, "quarters.json", {})
    valuation = _load(root, "valuation.json")
    peers = _load(root, "peers.json")
    sources = _load(root, "sources.json", [])
    comparison = _load(root, "comparison.json")

    ids: set[str] = set()
    out = [f"# 研究简报：{company or 'CIK ' + str(spec.get('cik'))}", ""]
    out.append(f"- 截止日：{spec.get('as_of')}（截止时刻 {spec.get('cutoff_at') or '见 request.json'}，只用这之前 SEC 已接受的申报）")
    if spec.get("start"):
        out.append(f"- 研究区间：{spec['start']} 至 {spec.get('as_of')}（覆盖整个区间，不只是最近一期）")
    else:
        out.append("- 研究区间：默认窗口（截止日前约 2 年的季度和最近几个财年）")
    if spec.get("focus"):
        out.append(f"- 研究重点：{spec['focus']}")
    if unread := (_load(root, "snapshot.json", {}) or {}).get("unread_filings"):
        from .report import unread_text

        out.append(f"- 程序没有完整读到的章节：{unread_text(', '.join(unread))}。用读到的内容和表格写；这些章节里的事不要写成“公司没有披露”。")
    from .core import CURRENCY, money_unit

    out.append(f"- 数字单位：金额一律为{money_unit()}（1 亿 = 1e8），比率为百分比。引用时写表格最后一列的 ID。"
               + ("" if CURRENCY.get() == "USD" else f" 这家公司以 {CURRENCY.get()} 报告：写金额时用{money_unit()}，不要换算成美元。"))
    out.append("- 表里的“—”只表示程序没有取到这个数，不表示公司没有披露：申报原文里可能有，正文不要据此写“未披露”。")
    out.append("- 短 ID（如 fact:revenue:FY2024、fact:revenue:FY2025Q3、fact:revenue:FY2025YTD-Q3）可直接作为引用；"
               "也可以在句子里写 {fact:revenue:FY2025Q3}，程序会换成准确的数字和单位。单季、申报累计和单季相加是不同的 ID，不要混用。")
    out += ["", "## 年度数据（metrics.json、observations.json）", ""]
    from .core import INDUSTRY_LABELS, research_industry

    kind = research_industry(root)
    lines, found = annual_table(metrics, observations, kind)
    out += lines
    ids |= found
    out.append("")
    out.append("财年按“开始日加 364 天所在的年份”命名，与季度表一致。" + _own_years(root, metrics, observations))
    if kind in ("bank", "lender", "broker"):
        out.append("")
        out.append(
            f"这是一家{INDUSTRY_LABELS[kind]}：毛利润、毛利率、营业利润率、EBITDA、"
            + ("经营现金流、自由现金流、资本开支、" if kind != "broker" else "自由现金流、资本开支、")
            + "净债务对它不适用，不要写，也不算缺口。用净利息收入、非利息收入、效率比、拨备、存贷款、ROE 和 ROA 说明经营。"
            "净息差、资本充足率（如一级资本充足率）等以平均余额或监管口径计算的比率，只引用申报原文给出的数值，不要用表中的期末数自己算。"
        )
    elif kind == "insurance":
        out.append("")
        out.append("这是一家保险公司：毛利润、毛利率、EBITDA、资本开支和净债务对它不适用，不要写，也不算缺口。"
                   "用已赚保费、赔付及给付、赔付率说明承保；综合成本率只引用申报原文给出的数值。")
    from .check import anomaly_applies

    found_anomalies = [a for a in (_load(root, "anomalies.json", []) or []) if anomaly_applies(kind, a["metric"])]
    if found_anomalies:
        out += ["", "## 需要解释的异常变动（程序按同比变动超过 50% 且金额超过收入 2% 标出）", ""]
        from .check import METRIC_NAMES

        for a in found_anomalies:
            out.append(
                f"- {METRIC_NAMES.get(a['metric'], a['metric'])}：{a['previous_period']} 财年 {money(a['previous'])} → "
                f"{a['period']} 财年 {money(a['value'])}（{a['change']:+.0%}）。写趋势时引用申报原文说明原因；"
                "原文给出一次性金额时，写“剔除后约为 X”并引用原文，不要自己估算；"
                "剔除一次性项目的口径只能取公司自己的调节表（本段证据开头的表格），按单元格引用，并写明属于非 GAAP 口径。"
            )
    lines, found = adjusted_table(root)
    out += lines
    ids |= found
    out += ["", "## 季度数据（quarters.json，单季值）", ""]
    lines, found = quarter_table(series, kind)
    out += lines
    ids |= found
    out += ["", "## 估值（valuation.json）", ""]
    lines, found = valuation_table(valuation)
    out += lines
    ids |= found
    lines, found = peer_lines(peers)
    if lines:
        out += ["", "## 同业对比（peers.json，各公司区间内最近一个财年，同一口径）", ""] + lines
        ids |= found
    if comparison:
        summary = comparison.get("summary") or {}
        out += ["", "## 与上一版本相比（comparison.json）", ""]
        out.append(
            f"新申报 {summary.get('new_filings', 0)} 份，新期间 {summary.get('new_periods', 0)} 项，"
            f"修订 {summary.get('revisions', 0)} 项，无法比较 {summary.get('incomparable', 0)} 项。"
        )
        for filing in comparison.get("new_filings") or []:
            accession = filing.get("accession") or filing.get("id")
            if accession:
                ids.add(accession)
                out.append(f"- 新申报 {accession}：{filing.get('form', '')} {filing.get('report_date') or filing.get('reportDate') or ''}")
    from .evidence import transcript_status

    call_note = {
        "ok": "业绩电话会：已收入截止日前召开的电话会发言（证据里的 call 段落，按发言人引用；数字以财报为准）。",
        "not_configured": "业绩电话会：没有配置数据源，本研究不含电话会内容（可选资料，不影响交付）。",
        "no_ticker": "业绩电话会：公司没有交易代码，无法匹配电话会（可选资料）。",
        "no_match": "业绩电话会：没有找到截止日前召开、且已有文字稿的电话会（可选资料）。",
        "error": "业绩电话会：读取失败（可选资料，不影响交付）。",
    }.get(transcript_status(root))
    if call_note:
        out += ["", "- " + call_note]
    out += ["", "## 申报清单（sources.json；accession 可作为整份申报的引用）", ""]
    for source in sorted(sources, key=lambda s: (s.get("reportDate") or "", s["id"]), reverse=True):
        ids.add(source["id"])
        out.append(f"- {source['id']}：{filing_label(source)}")
    return "\n".join(out) + "\n", ids


# --- evidence selection -----------------------------------------------------


def load_evidence(root: Path) -> list[dict]:
    """Evidence filings, newest first, each with its sections' paragraphs."""
    index = _load(root, "evidence/index.json", []) or []
    filings = []
    for entry in index:
        data = _load(root, entry["file"])
        if data:
            filings.append(data)
    filings.sort(key=lambda f: (f.get("report_date") or "", f.get("accession")), reverse=True)
    return filings


def _form(filing) -> str:
    return (filing.get("form") or "").split("/")[0]


def _of_form(filings, form):
    return [f for f in filings if _form(f) == form]


def _paragraphs(filing, section):
    return [
        {**p, "accession": filing["accession"], "form": filing.get("form"), "report_date": filing.get("report_date")}
        for p in (filing.get("sections") or {}).get(section) or []
    ]


MAX_TABLES_PER_FILING = 15


def _tables(filing, within):
    """The filing's data tables that sit in the given sections."""
    return [t for t in _paragraphs(filing, "table") if t.get("within") in within][:MAX_TABLES_PER_FILING]


# Notes a section reads, by words of the note's heading or caption (US GAAP
# note titles, English): segment and revenue breakdowns for business and
# trends, debt and leases for trends, contingencies and litigation for risks.
NOTE_WORDS = {
    "business": re.compile(r"\b(segment|segments|disaggregat\w*|revenue|geograph\w*|products?)\b", re.I),
    "trends": re.compile(r"\b(segment|segments|disaggregat\w*|revenue|debt|borrowings?|income tax\w*|restructur\w*|impairment|share repurchase\w*|earnings per share)\b", re.I),
    "risks": re.compile(r"\b(contingenc\w*|commitments?|litigation|legal|guarantee\w*|concentration\w*|credit risk)\b", re.I),
    "judgments": re.compile(r"\b(segment|segments|disaggregat\w*|revenue)\b", re.I),
}
MAX_NOTE_ITEMS = 25
# A company's own reconciliation of a non-GAAP measure (free cash flow or
# earnings excluding items): the only basis for an "excluding one-off items"
# figure. The program adds back nothing itself.
NON_GAAP = re.compile(r"\b(non-gaap|adjusted|excluding|exclude[sd]?|one-time|one-off|special items|free cash flow)\b", re.I)


def adjusted_table(root) -> tuple[list[str], set]:
    """The company's own reconciliations the program could add up, by cell."""
    from .adjustments import load, main_ones, shown, unit_of
    from .core import money_unit

    items = main_ones(load(root), 4)
    if not items:
        return [], set()
    out = ["", "## 公司披露的非 GAAP 调整（程序已核对各行相加等于调整后数值；名称是公司原文，不要称为一次性项目，写明属于非 GAAP 口径）", ""]
    ids = set()
    for item in items:
        whole = [i for i, c in enumerate(item["columns"]) if not c["part"]] or list(range(len(item["columns"])))
        for i in whole[:3]:
            column = item["columns"][i]
            out.append(f"- {item['to']}｜{column['heading'] or column['measure']}｜{column['measure']}｜单位 {unit_of(column, money_unit().replace('亿', ''))}：" + "；".join(
                f"{'减 ' if line['role'] == 'adjustment' and line['sign'] < 0 else ''}{line['label']} {shown(line['values'][i], column)} [{line['cells'][i]}]"
                for line in item["lines"] if line["cells"][i]))
            ids |= {line["cells"][i] for line in item["lines"] if line["cells"][i]}
    return out, ids


def non_gaap_tables(filings) -> list[dict]:
    """Earnings-release and note tables that reconcile a non-GAAP measure."""
    found = []
    for filing in filings:
        for section in ("presstable", "notetable", "table"):
            for p in _paragraphs(filing, section):
                if NON_GAAP.search((p.get("heading") or "") + " " + p["text"][:400]):
                    found.append(p)
    return found[:8]
# Rows of one table a brief shows (the rest stay citable in the evidence file).
MAX_BRIEF_ROWS = 40
# Speaker turns of an earnings call a section reads.
MAX_CALL_ITEMS = 30


def _notes_for(filing, task):
    """The note tables and paragraphs of one filing that ``task`` reads."""
    words = NOTE_WORDS.get(task)
    if not words:
        return []
    hits = [
        p for p in _paragraphs(filing, "notetable") + _paragraphs(filing, "notes")
        if words.search((p.get("heading") or "") + " " + p["text"][:200])
    ]
    return hits[:MAX_NOTE_ITEMS]


def _normal(text: str) -> str:
    return re.sub(r"[^a-z]+", " ", text.lower()).strip()


def _focus_hit(paragraph, terms) -> bool:
    if not terms:
        return False
    text = (paragraph.get("heading", "") + " " + paragraph.get("text", "")).lower()
    return any(re.search(r"\b" + re.escape(t) + r"\b", text) for t in terms)


def select_paragraphs(filings, task, *, terms=(), new_accessions=(), cited=()):
    """Candidate paragraphs for ``task``, in reading order of priority."""
    # Annual reports: 10-K, or a foreign issuer's 20-F / 40-F, newest first.
    tenks = sorted(_of_form(filings, "10-K") + _of_form(filings, "20-F") + _of_form(filings, "40-F"),
                   key=lambda f: (f.get("report_date") or "", f.get("accession")), reverse=True)
    tenqs, press = _of_form(filings, "10-Q"), _of_form(filings, "8-K")
    chosen = []
    if task == "business":
        if tenks:
            # Tables first: segment, product and region figures live in them.
            chosen += [
                t for t in _tables(tenks[0], ("business", "mdna"))
                if _BUSINESS_WORDS.search(t.get("heading", "") + " " + t["text"])
            ]
            chosen += _paragraphs(tenks[0], "business")
            chosen += [p for p in _paragraphs(tenks[0], "mdna") if _BUSINESS_WORDS.search(p["heading"] + " " + p["text"])]
            chosen += _notes_for(tenks[0], "business")
    elif task == "trends":
        # The company's own non-GAAP reconciliations first: an "excluding
        # one-off items" figure may come only from them.
        chosen += non_gaap_tables(press[:2] + tenks[:1])
        for filing in tenks + tenqs[:2]:
            chosen += _tables(filing, ("mdna",))
        for filing in tenks:
            chosen += _paragraphs(filing, "mdna")
        for filing in tenqs[:2]:
            chosen += _paragraphs(filing, "mdna")
        for filing in press:
            chosen += _paragraphs(filing, "press")
        for filing in press[:2]:
            chosen += _paragraphs(filing, "presstable")
        for filing in tenks[:1] + tenqs[:1]:
            # Management's words on the quarter, with the figures in the filings.
            chosen += _paragraphs(filing, "call")[:MAX_CALL_ITEMS]
        for filing in tenks[:1] + tenqs[:1]:
            chosen += _notes_for(filing, "trends")
    elif task == "risks":
        if tenks:
            chosen += _paragraphs(tenks[0], "risk")
            chosen += _notes_for(tenks[0], "risks")
        known = {_normal(p["text"]) for p in chosen}
        for filing in tenqs:
            for p in _paragraphs(filing, "risk"):
                key = _normal(p["text"])
                if key not in known:
                    known.add(key)
                    chosen.append(p)
    elif task == "judgments":
        for filing in tenks[:1] + tenqs[:1]:
            chosen += _paragraphs(filing, "call")[:MAX_CALL_ITEMS // 2]
        if tenks:
            chosen += _paragraphs(tenks[0], "business")[:40]
            chosen += _paragraphs(tenks[0], "mdna")
            chosen += _paragraphs(tenks[0], "risk")[:40]
        for filing in tenqs[:1]:
            chosen += _paragraphs(filing, "mdna")
        for filing in press[:1]:
            chosen += _paragraphs(filing, "press")
    elif task == "changes":
        for filing in filings:
            if filing["accession"] in new_accessions:
                for section in ("mdna", "press", "risk"):
                    chosen += _paragraphs(filing, section)
    elif task.startswith("review"):
        wanted = set(cited)
        for filing in filings:
            for section in (filing.get("sections") or {}):
                chosen += [p for p in _paragraphs(filing, section) if p["id"] in wanted]
        for filing in filings:
            if filing["accession"] in new_accessions:
                for section in ("mdna", "press"):
                    chosen += _paragraphs(filing, section)
    # valuation and peers read the tables in common.md; no paragraphs of their own.
    seen, ordered = set(), []
    for p in chosen:
        if p["id"] not in seen:
            seen.add(p["id"])
            ordered.append(p)
    if terms:
        # Stable: focus hits move ahead, the rest keep their order.
        ordered = [p for p in ordered if _focus_hit(p, terms)] + [p for p in ordered if not _focus_hit(p, terms)]
    return ordered


def fit(paragraphs, budget=BRIEF_CHARS):
    """Paragraphs that fit the budget, and the ones left out."""
    kept, left, used = [], [], 0
    for p in paragraphs:
        size = len(p["text"]) + len(p.get("heading") or "") + 80
        if used + size <= budget:
            kept.append(p)
            used += size
        else:
            left.append(p)
    return kept, left


def _omitted_summary(left):
    """'accession section: p3–p9, p12' lines for what did not fit."""
    groups = {}
    for p in left:
        accession, _, local = p["id"].partition("#")
        section, _, number = local.rpartition("-p")
        groups.setdefault((accession, section), []).append(int(number) if number.isdigit() else number)
    lines = []
    for (accession, section), numbers in sorted(groups.items()):
        numbers = sorted(n for n in numbers if isinstance(n, int))
        spans, start = [], None
        for i, n in enumerate(numbers):
            if start is None:
                start = n
            if i + 1 == len(numbers) or numbers[i + 1] != n + 1:
                spans.append(f"p{start}" if start == n else f"p{start}–p{n}")
                start = None
        lines.append(f"- evidence/{accession}.json 的 {section}：{', '.join(spans)}")
    return lines


TASK_TITLES = {
    "business": "业务",
    "trends": "财务趋势",
    "risks": "风险",
    "valuation": "估值",
    "peers": "同业对比",
    "changes": "本次变化",
    "judgments": "核心判断",
}


def evidence_entry(p: dict, prefix: str = "") -> str:
    """One piece of evidence as a writer reads it. A table is its caption, then
    one numbered row per line; each figure carries its column, so a cell is cited
    (<ID>:r<row>c<column>) by copying, never by counting."""
    heading = f"〔{p['heading']}〕" if p.get("heading") else ""
    if not p.get("rows"):
        return f"[{p['id']}] {prefix}{heading}{p['text']}"
    rows = [
        f"r{r}: " + " | ".join(f"c{c}: {cell}" if c > 1 and re.search(r"\d", cell) else cell for c, cell in enumerate(row, 1))
        for r, row in enumerate(p["rows"][:MAX_BRIEF_ROWS], 1)
    ]
    if len(p["rows"]) > MAX_BRIEF_ROWS:
        rows.append(f"（后面还有 {len(p['rows']) - MAX_BRIEF_ROWS} 行未列出）")
    return f"[{p['id']}] {prefix}表格{heading}\n" + "\n".join(rows)


CELL_NOTE = "表格里的单个数字可以按单元格引用：表格 ID 后加 :r行c列（行号在每行开头，列号在每个数字前面，照抄即可），例如 …#notetable-p3:r2c4。"


def task_brief(task, title, paragraphs, left, common_ids, checklist=()):
    out = [f"# 本段证据：{title}", ""]
    applicable = [item["label"] for item in checklist if item["applicable"]]
    if applicable:
        out.append("本段必须覆盖（程序会逐项检查）：" + "；".join(applicable) + "。")
        out.append("")
    exempt = [f"{item['label']}（{item['reason']}）" for item in checklist if not item["applicable"] and item.get("reason")]
    if exempt:
        out.append("本段不要求：" + "；".join(exempt) + "。")
        out.append("")
    if not paragraphs:
        out.append("本段没有单独的申报段落，依据上面共用简报里的表格写作。")
    current = None
    for p in paragraphs:
        group = (p["accession"], p.get("form"), p.get("report_date"))
        if group != current:
            current = group
            out += ["", f"## {p.get('form')} {p.get('report_date') or ''}（{p['accession']}）", ""]
        out.append(evidence_entry(p))
    if left:
        out += ["", "## 未收录（篇幅所限；需要其中内容时写进 needs，程序会补给你）", ""] + _omitted_summary(left)
    ids = sorted({p["id"] for p in paragraphs})
    out += ["", "## 本段可引用的段落 ID", ""]
    out.append(", ".join(ids) if ids else "（无，引用共用简报表格里的 ID）")
    out.append("")
    out.append("共用简报表格里的数字 ID（含短 ID）和申报 accession 同样可以引用。不要引用两份简报里都没有出现的 ID。")
    if any(p.get("rows") for p in paragraphs):
        out.append(CELL_NOTE)
    return "\n".join(out) + "\n", set(ids) | common_ids


def build_briefs(root: Path, *, sections=(), base_judgments=()) -> dict:
    """Write briefs/ and return a summary for the workflow and validation."""
    request = _load(root, "request.json", {}) or {}
    snapshot = _load(root, "snapshot.json", {}) or {}
    comparison = _load(root, "comparison.json") or {}
    from .core import CURRENCY, research_currency

    CURRENCY.set(research_currency(root))
    folder = root / "briefs"
    folder.mkdir(exist_ok=True)
    for old in folder.glob("*.md"):
        old.unlink()
    common, common_ids = common_brief(root, request, snapshot.get("company"))
    (folder / COMMON_FILE).write_text(common, encoding="utf-8")

    filings = load_evidence(root)
    terms = focus_terms(request.get("focus"))
    new_accessions = {
        f.get("accession") or f.get("id") for f in comparison.get("new_filings") or [] if isinstance(f, dict)
    }
    tasks = [(s, TASK_TITLES.get(s, s), {}) for s in sections]
    if not base_judgments:
        tasks.append(("judgments", TASK_TITLES["judgments"], {}))
    for judgment in base_judgments or []:
        tasks.append(
            (f"review-{judgment['id']}", f"复核判断 {judgment['id']}", {"cited": judgment.get("sources") or []})
        )
    summary = {"common_chars": len(common), "tasks": {}, "truncated": []}
    from .check import References, coverage_items
    from .core import research_industry

    refs = References(root)
    kind = research_industry(root)
    for task, title, extra in tasks:
        candidates = select_paragraphs(filings, task, terms=terms, new_accessions=new_accessions, cited=extra.get("cited", ()))
        kept, left = fit(candidates)
        checklist = coverage_items(refs, task, new_filings=sorted(new_accessions), kind=kind)
        text, ids = task_brief(task, title, kept, left, common_ids, checklist)
        if task.startswith("review-"):
            judgment = next(j for j in base_judgments if f"review-{j['id']}" == task)
            text = (
                f"# 待复核的判断 {judgment['id']}\n\n{judgment['statement']}\n\n原引用：{', '.join(judgment.get('sources') or []) or '无'}\n\n"
                + text
            )
        (folder / f"{task}.md").write_text(text, encoding="utf-8")
        summary["tasks"][task] = {"paragraphs": len(kept), "left_out": len(left), "chars": len(text), "citable": len(ids)}
        if left:
            summary["truncated"].append(task)
    (folder / "index.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return summary


SUPPLEMENT_CHARS = 40_000
_YEAR = re.compile(r"\b(20\d\d)\b")
_PARA_ID = re.compile(r"\b(\d{10}-\d{2}-\d{6}#[a-z]+-p\d+)\b")


def need_terms(needs) -> tuple[list[str], set[str], set[str]]:
    """(words, years, paragraph IDs) a subagent's ``needs`` name."""
    text = " ".join(str(n) for n in needs or [])
    words = focus_terms(text)
    return sorted(set(words)), set(_YEAR.findall(text)), set(_PARA_ID.findall(text))


def brief_path(task: str) -> str:
    """The brief a subagent's task was written from, in the research folder:
    a part of the report, a follow-up question (its qid) or the memo."""
    if re.match(r"^q\d+$", task):
        return f"answers/{task}/brief.md"
    return "memo/brief.md" if task == "memo" else f"briefs/{task}.md"


def needs_path(task: str) -> str:
    """Where the host writes what that subagent lacks, beside its other drafts."""
    if re.match(r"^q\d+$", task):
        return f"answers/{task}/needs.json"
    return "memo/needs.json" if task == "memo" else f"analysis/needs-{task}.json"


def supplement(root: Path, task: str, needs) -> dict:
    """More evidence for a subagent that said what it lacks.

    Paragraphs its brief did not carry, the ones its ``needs`` name first:
    a paragraph ID it asks for, then paragraphs whose words or year match,
    then what the brief left out for space. Nothing is written; the
    workflow sends the text with the task again.
    """
    brief = root / brief_path(task)
    shown = set(re.findall(r"^\[([^\]]+)\]", brief.read_text(encoding="utf-8"), re.M)) if brief.exists() else set()
    words, years, wanted = need_terms(needs)
    filings = load_evidence(root)
    request = _load(root, "request.json", {}) or {}
    own = {p["id"] for p in select_paragraphs(filings, task, terms=focus_terms(request.get("focus")))} if task in TASK_TITLES else set()
    scored = []
    for order, filing in enumerate(filings):
        for section in filing.get("sections") or {}:
            for p in _paragraphs(filing, section):
                if p["id"] in shown:
                    continue
                text = (p.get("heading", "") + " " + p.get("text", "")).lower()
                score = 0
                if p["id"] in wanted:
                    score += 100
                score += sum(3 for w in words if re.search(r"\b" + re.escape(w) + r"\b", text))
                if years and any(y in (p.get("report_date") or "") or y in text for y in years):
                    score += 1
                if p["id"] in own:
                    score += 1
                if score:
                    scored.append((-score, order, p))
    scored.sort(key=lambda item: (item[0], item[1]))
    kept, _left = fit([p for _, _, p in scored], SUPPLEMENT_CHARS)
    lines = [f"# 补充证据：{TASK_TITLES.get(task, task)}", ""]
    if not kept:
        lines.append("研究文件夹里找不到与所缺内容相关的其他段落。仍缺的部分写进 open_questions，不要猜。")
    for p in kept:
        lines.append(evidence_entry(p, f"{p.get('form')} {p.get('report_date') or ''} "))
    if kept:
        lines += ["", "以上段落 ID 都可以引用。" + (CELL_NOTE if any(p.get("rows") for p in kept) else "")]
    return {"task": task, "paragraphs": len(kept), "text": "\n".join(lines) + "\n"}
