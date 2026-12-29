"""report.html: the research as a reader sees it.

Every claim carries numbered superscript citations. A citation names its
source in words (which filing, which section, which figure), shows an excerpt
on hover, and links to the SEC document; the source list at the end groups the
citations by filing. Raw accession numbers and paragraph IDs never appear in
the body text: only in the source list's small print and in link targets.
"""

import html
import json
import re

from . import charts
from .briefs import cash_label
from .core import fiscal_year, hundred_millions

esc = html.escape

METRIC_NAMES = {
    "revenue": "营业收入",
    "net_income": "净利润",
    "assets": "总资产",
    "liabilities": "总负债",
    "equity": "股东权益",
    "operating_cashflow": "经营现金流",
    "capex": "资本开支",
    "free_cashflow": "自由现金流",
    "net_margin": "净利率",
    "revenue_growth": "收入增长率",
    "debt_ratio": "资产负债率",
    "cash_conversion": "现金流转化率",
    "gross_profit": "毛利润",
    "gross_margin": "毛利率",
    "operating_income": "营业利润",
    "operating_margin": "营业利润率",
    "ebitda": "EBITDA（营业利润 + 折旧摊销）",
    "cash": "现金及短期投资",
    "debt": "债务",
    "debt_total": "债务合计",
    "net_debt": "净债务",
    "roe": "ROE（净利润 / 期末权益）",
    "shareholder_return": "股东回报（买入本公司股票 + 分红）",
    "payout_of_fcf": "股东回报占自由现金流",
    "sbc": "股权激励",
    "sbc_ratio": "股权激励占收入",
    "net_interest_income": "净利息收入",
    "noninterest_income": "非利息收入",
    "noninterest_expense": "非利息支出",
    "provision": "信贷损失拨备",
    "deposits": "存款（期末）",
    "loans": "贷款（期末，扣除拨备前）",
    "net_revenue": "净收入（净利息收入 + 非利息收入）",
    "efficiency_ratio": "效率比（非利息支出 / 净收入）",
    "loan_to_deposit": "贷存比（期末）",
    "provision_ratio": "拨备占期末贷款",
    "roa": "ROA（净利润 / 期末总资产）",
    "premiums": "已赚保费",
    "claims": "赔付及给付",
    "loss_ratio": "赔付率（赔付 / 已赚保费）",
}
# What the rows above are worked out from: named where a source is, no rows of their own.
INPUT_NAMES = {
    "cost_of_revenue": "营业成本",
    "d_and_a": "折旧和摊销",
    "buybacks": "买入本公司股票",
    "dividends": "分红",
    "debt_current": "一年内到期的长期债务",
    "short_borrowings": "短期借款",
    "other_short_borrowings": "其他短期借款",
    "short_investments": "短期投资",
    "noncontrolling_interest": "少数股东权益",
    "mezzanine_equity": "可赎回及其他权益",
}
RATIOS = {"net_margin", "revenue_growth", "debt_ratio", "cash_conversion", "gross_margin", "operating_margin", "roe", "payout_of_fcf", "sbc_ratio",
          "efficiency_ratio", "loan_to_deposit", "provision_ratio", "roa", "loss_ratio"}
# Rows only one kind of company shows (core.INDUSTRY_METRICS / INDUSTRY_MEASURES).
INDUSTRY_ROWS = {"net_interest_income", "noninterest_income", "noninterest_expense", "provision", "deposits", "loans",
                 "net_revenue", "efficiency_ratio", "loan_to_deposit", "provision_ratio", "roa", "premiums", "claims", "loss_ratio"}
ANNUAL_FIELDS = list(METRIC_NAMES)
# Inputs of each calculated row, for its source dots.
DERIVED_INPUTS = {
    "free_cashflow": ("operating_cashflow", "capex"),
    "net_margin": ("net_income", "revenue"),
    "debt_ratio": ("liabilities", "assets"),
    "cash_conversion": ("operating_cashflow", "net_income"),
    "revenue_growth": ("revenue",),
    "gross_profit": ("gross_profit", "revenue", "cost_of_revenue"),
    "gross_margin": ("gross_profit", "revenue", "cost_of_revenue"),
    "operating_margin": ("operating_income", "revenue"),
    "ebitda": ("operating_income", "d_and_a"),
    "debt_total": ("debt", "debt_current", "short_borrowings", "other_short_borrowings"),
    "net_debt": ("debt", "debt_current", "short_borrowings", "other_short_borrowings", "cash", "short_investments"),
    "roe": ("net_income", "equity"),
    "shareholder_return": ("buybacks", "dividends"),
    "payout_of_fcf": ("buybacks", "dividends", "operating_cashflow", "capex"),
    "sbc_ratio": ("sbc", "revenue"),
    "net_revenue": ("net_interest_income", "noninterest_income"),
    "efficiency_ratio": ("noninterest_expense", "revenue"),
    "loan_to_deposit": ("loans", "deposits"),
    "provision_ratio": ("provision", "loans"),
    "roa": ("net_income", "assets"),
    "loss_ratio": ("claims", "premiums"),
}
QUARTER_FIELDS = ["revenue", "net_income", "operating_cashflow", "capex", "assets", "liabilities", "equity"]
EVIDENCE_SECTIONS = {"business": "业务概览", "risk": "风险因素", "mdna": "管理层讨论与分析", "press": "业绩新闻稿", "table": "表格",
                     "notes": "财报附注", "notetable": "附注表格", "presstable": "业绩公告表格", "call": "业绩电话会"}
VERDICTS = {
    "support": ("支持", "good"),
    "weaken": ("削弱", "bad"),
    "mixed": ("好坏参半", "warn"),
    "insufficient": ("证据不足", "muted"),
}
STATES = {"partial": ("已交付", "good"), "blocked": ("受阻", "warn"), "invalid": ("校验未通过", "bad")}
SECTION_TITLES = [
    ("changes", "本次变化"),
    ("business", "业务"),
    ("trends", "财务趋势"),
    ("peers", "同业比较"),
    ("valuation", "估值"),
    ("risks", "风险"),
]
ACCESSION = re.compile(r"\b\d{10}-\d{2}-\d{6}\b")

def unread_text(filings: str) -> str:
    """"20-F 2025-12-31 (mdna+notes), …" with the sections' names in Chinese."""
    return re.sub(r" \(([a-z+]+)\)", lambda m: "（" + "、".join(EVIDENCE_SECTIONS.get(k, k) for k in m[1].split("+")) + "）", filings).replace(", ", "、")


# The checker's gaps, said in Chinese (mirrors the result card's wording).
GAP_RULES = [
    (r"^Narrative analysis not supplied$", lambda m: "还没有文字分析。"),
    (r"^(\d+) analysis claims removed", lambda m: f"有 {m[1]} 条分析找不到原文出处，已删除。"),
    (r"^Analysis section unavailable:(\w+)$", lambda m: f"「{dict(SECTION_TITLES).get(m[1], m[1])}」这一节没有写出来。"),
    (r"^Workbook recalculation not verified$", lambda m: "Excel 公式没能自动复算，请打开后检查。"),
    (r"^Only (\d+) fiscal quarters available", lambda m: f"截止日前只有 {m[1]} 个季度的数据（目标 8 个）。"),
    (r"^Quarterly values unavailable: (.*)$", lambda m: _quarter_gaps(m[1])),
    (r"^Workflow did not finish: (.*)$", lambda m: f"流程没有跑完：{m[1]}"),
    (r"^Historical market data and valuation", lambda m: "未提供估值：历史股价数据无法按截止日核实。"),
    (r"^Valuation unavailable: foreign private issuer", lambda m: "估值未提供：境外发行人的股价按 ADS 计、股数按普通股计，没有可靠的 ADS 比例和汇率，不计算倍数。"),
    (r"^Valuation unavailable: no price or share count", lambda m: "估值未提供：研究日期附近没有可用的股价或流通股数。"),
    (r"^Valuation unavailable: market data unavailable", lambda m: "估值未提供：没有取到历史行情数据。"),
    (r"^Valuation unavailable: (.*)$", lambda m: f"估值未提供：{m[1]}"),
    (r"^Filing document too large to read: (.*)$", lambda m: f"申报文件 {m[1]} 过大，没有读取正文；它的财务数据照常使用。"),
    (r"^Filing sections not read: (.*)$", lambda m: f"这些申报里有章节没有完整读出，相关的原因分析可能偏薄；财务数据和其余章节照常使用：{unread_text(m[1])}。"),
    (r"^(\d{4}-\d{2}-\d{2}):([a-z_]+)$", lambda m: f"{m[1]} 这一期缺少{metric_name(m[2])}。"),
    (r"^Foreign private issuer: ", lambda m: "这是一家境外发行人：按年报（20-F 或 40-F）做年度分析，不提交 10-Q，所以没有季度数据。"),
    (r"^Peer data unavailable: (\d+)$", lambda m: f"同业公司（CIK {m[1]}）的数据没有取到，对比表中留空。"),
    (r"^Financial company: ", lambda m: "这是一家银行或金融机构：经营现金流、自由现金流和现金转化率不能衡量它的现金创造能力，相关数字仅作参考。"),
    (r"^Fewer than three fiscal years available$", lambda m: "年度数据不足三年。"),
    (r"^Fewer than two fiscal years in the research range$", lambda m: "研究区间内不足两个财年，无法计算年度增长率。"),
    (r"^Quarterly data starts after the research start: (.*)$", lambda m: f"季度数据从 {m[1]} 才开始，晚于所选的研究开始日期。"),
    (r"^Unsupported capital expenditure sign:(.*)$", lambda m: f"{m[1]} 的资本开支符号异常，未使用。"),
    (r"^Balance sheet item without a standard tag:(.*)$", lambda m: f"{m[1]} 的资产负债表里，有一项列在负债和股东权益之间，申报没有用标准标签标注；金额由公司自己的合计倒推。"),
]


def metric_name(key):
    return METRIC_NAMES.get(key) or INPUT_NAMES.get(key) or key


def _quarter_gaps(items):
    """"2024-12-31:net_income, ..." as each metric with the quarters it lacks."""
    more = items.endswith(" …")
    lacking = {}
    for item in items.removesuffix(" …").split(", "):
        end, _, key = item.partition(":")
        lacking.setdefault(key, []).append(end)
    return "部分季度数值缺失：" + "；".join(f"{metric_name(k)}（{'、'.join(ends)}）" if k else "、".join(ends) for k, ends in lacking.items()) + ("等" if more else "") + "。"


def gap_text(gap):
    for pattern, say in GAP_RULES:
        match = re.match(pattern, gap)
        if match:
            return say(match)
    return gap


def unit():
    from .core import money_unit

    return money_unit()


def money(value):
    """An amount in 亿 (1e8) of the reporting currency (see ``unit``)."""
    if value is None:
        return "—"
    amount = value / 1e8
    digits = 0 if abs(amount) >= 1000 else 1 if abs(amount) >= 10 else 2
    return hundred_millions(value, digits)


def value_text(key, value):
    if value is None:
        return "—"
    return f"{value:.1%}" if key in RATIOS else money(value)


def multiple(value):
    return "—" if value is None else f"{value:,.1f}x"


class Sources:
    """Resolves every citable ID to words, and numbers the ones the text cites."""

    def __init__(self, company, filings, facts, paragraphs, prices, valuation_rows):
        self.company = company
        self.filings = filings  # accession -> {url, form, report_date, accepted, company}
        self.facts = facts  # source_id -> {metric, end, value, accession}
        self.paragraphs = paragraphs  # id -> {text, url}
        self.prices = prices  # price id -> price row
        self.valuation_rows = valuation_rows  # row id -> row
        self.numbers = {}

    def filing_name(self, accession):
        filing = self.filings.get(accession)
        if not filing:
            return "SEC 申报文件"
        company = filing.get("company") or self.company
        form = filing.get("form") or ""
        report = filing.get("report_date") or ""
        accepted = (filing.get("accepted") or "")[:10]
        if form.startswith(("10-K", "20-F", "40-F")):
            kind = (f"{fiscal_year(report)} 财年年报" if report else "年报") + (f"（{form.split('/')[0]}）" if not form.startswith("10-K") else "")
        elif form.startswith("10-Q"):
            kind = f"季报（截至 {report}）" if report else "季报"
        elif form.startswith("8-K"):
            kind = "业绩新闻稿"
        else:
            kind = form or "申报文件"
        return f"{company} {kind}" + (f"（{form}，{accepted} 提交）" if accepted else f"（{form}）")

    def describe(self, ref):
        """(group key, group title, group url, detail, excerpt, url) for one ID."""
        if ref in self.paragraphs:
            accession, _, anchor = ref.partition("#")
            section, _, number = anchor.rpartition("-p")
            paragraph = self.paragraphs[ref]
            if paragraph.get("rows"):
                detail = f"表格 · 第 {number} 张" + (f"：{paragraph['heading'][:80]}" if paragraph.get("heading") else "")
            else:
                detail = f"{EVIDENCE_SECTIONS.get(section, section)} · 第 {number} 段"
            url = paragraph.get("url") or self.filings.get(accession, {}).get("url", "")
            excerpt = "" if paragraph.get("rows") else paragraph["text"][:280]
            return accession, self.filing_name(accession), url, detail, excerpt, url if paragraph.get("rows") else at_passage(url, paragraph["text"])
        if ref in self.facts:
            fact = self.facts[ref]
            accession = fact["accession"]
            url = self.filings.get(accession, {}).get("url", "")
            name = metric_name(fact["metric"])
            company = self.filings.get(accession, {}).get("company") or ""
            prefix = f"{company} " if company and company != self.company else ""
            detail = f"{prefix}{name}（{fact['end']}）" + (f" · 报表行名 {fact['line']}" if fact.get("line") else "")
            excerpt = f"{'由申报数值计算' if fact.get('derived') else '申报数值'} {fact['value']:,.0f} 美元（{money(fact['value'])} 亿）" if isinstance(fact.get("value"), (int, float)) else ""
            return accession, self.filing_name(accession), url, detail, excerpt, url
        if ref in self.filings:
            filing = self.filings[ref]
            return ref, self.filing_name(ref), filing.get("url", ""), "全文", "", filing.get("url", "")
        if ref in self.prices:
            price = self.prices[ref]
            return "market", "Yahoo Finance 日收盘价（已还原拆股）", price.get("url", ""), f"{price['date']} 收盘价 {price['close']:,.2f} 美元", price.get("source", ""), price.get("url", "")
        if ref in self.valuation_rows:
            row = self.valuation_rows[ref]
            detail = f"估值表 · {valuation_label(row)}"
            excerpt = f"市值 {money(row['market_cap'])} {unit()}，市盈率 {multiple(row.get('pe'))}，市销率 {multiple(row.get('ps'))}"
            return "tables", "本报告中的计算表", "#valuation", detail, excerpt, "#valuation"
        return "other", "其他来源", "", "来源", "", ""

    def table_html(self, ref):
        """A cited table, small enough for a hover card or the source list."""
        rows = (self.paragraphs.get(ref) or {}).get("rows")
        if not rows:
            return ""
        body = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row[:6]) + "</tr>" for row in rows[:12])
        more = f'<small>另有 {len(rows) - 12} 行，见原文</small>' if len(rows) > 12 else ""
        return f'<table class="mini">{body}</table>{more}'

    def cite(self, refs):
        """One mark per sentence, however many sources it has: it opens a card
        that lists them by filing, each a link to its place in the original. On
        paper, where nothing opens, the numbers of the source list stand there."""
        numbers, anchors = {}, ""
        for ref in dict.fromkeys(refs):
            if ref not in self.numbers:
                self.numbers[ref] = len(self.numbers) + 1
                anchors += f'<span id="cite-{self.numbers[ref]}"></span>'
            numbers[self.numbers[ref]] = ref
        if not numbers:
            return ""
        runs = []
        for n in sorted(numbers):
            if runs and n == runs[-1][-1] + 1:
                runs[-1].append(n)
            else:
                runs.append([n])
        printed = ", ".join(str(r[0]) if len(r) == 1 else f"{r[0]}–{r[-1]}" for r in runs)
        count = f" {len(numbers)}" if len(numbers) > 1 else ""
        return (f'{anchors}<span class="cite" tabindex="0" role="button" aria-label="{len(numbers)} 处出处">'
                f'<span class="mark">出处{count}</span><span class="nums">{printed}</span>{self._card(numbers)}</span>')

    def _card(self, numbers):
        """What a mark opens: ``{n: ref}`` grouped by filing, every line a link."""
        groups = {}
        for n in sorted(numbers):
            _, group, _, detail, excerpt, url = self.describe(numbers[n])
            groups.setdefault(group, []).append((n, detail, excerpt, url))
        alone = next(iter(numbers.values())) if len(numbers) == 1 else None
        out = ""
        for group, rows in groups.items():
            out += f"<b>{esc(group)}</b>"
            for n, detail, excerpt, url in rows:
                target = f'href="{esc(url, quote=True)}"' + ("" if url.startswith("#") else ' target="_blank" rel="noopener"') if url else f'href="#src-{n}"'
                value = (self.facts.get(numbers[n]) or {}).get("value")
                shown = f"<small>{money(value)} 亿</small>" if isinstance(value, (int, float)) and not alone else ""
                out += f'<a {target}><i>{n}</i><span>{esc(detail)}</span>{shown}</a>'
                if alone and excerpt:
                    out += f"<q>{esc(excerpt)}</q>"
        return f'<span class="card">{out}{self.table_html(alone) if alone else ""}</span>'

    def dot(self, refs):
        """A small source dot for a table number: hover names it, click opens the filing."""
        if not refs:
            return ""
        _, group, _, detail, excerpt, url = self.describe(refs[0])
        more = f" 等 {len(refs)} 项" if len(refs) > 1 else ""
        card = f'<span class="card"><b>{esc(group)}</b><span>{esc(detail)}{more}</span>' + (f"<q>{esc(excerpt)}</q>" if excerpt else "") + "</span>"
        target = f' href="{esc(url, quote=True)}" target="_blank" rel="noopener"' if url else ""
        return f'<a class="dot"{target} aria-label="来源">{card}</a>'

    def source_list(self, all_filings):
        """Numbered citations grouped by filing, then the filings nothing cited."""
        groups = {}
        ref_of = {n: ref for ref, n in self.numbers.items()}
        for ref, n in sorted(self.numbers.items(), key=lambda item: item[1]):
            key, title, url, detail, excerpt, link = self.describe(ref)
            groups.setdefault(key, {"title": title, "url": url, "items": []})["items"].append((n, detail, excerpt, link))
        out = '<section id="sources"><h2>' + charts.icon("sources") + '来源</h2><p class="note">点正文句末的“出处”，会列出这句话的全部来源，每条都能直接打开原文。打印版用上标数字对应下面的编号。</p><ol class="groups">'
        for key, group in groups.items():
            title = f'<a href="{esc(group["url"], quote=True)}" target="_blank" rel="noopener">{esc(group["title"])}</a>' if group["url"] else esc(group["title"])
            small = f'<small>SEC 编号 {esc(key)}</small>' if ACCESSION.fullmatch(key) else ""
            out += f'<li class="group"><div class="gtitle">{title}{small}</div><ul>'
            for n, detail, excerpt, link in group["items"]:
                out += f'<li id="src-{n}"><span class="num">{n}</span><div>' + (f'<a href="{esc(link, quote=True)}" target="_blank" rel="noopener">{esc(detail)}</a>' if link.startswith("http") else f"<span>{esc(detail)}</span>") + (f"<q>{esc(excerpt)}</q>" if excerpt else "") + self.table_html(ref_of[n]) + f'<a class="back" href="#cite-{n}">返回首引 ↑</a></div></li>'
            out += "</ul></li>"
        out += "</ol>"
        uncited = [a for a in all_filings if a not in groups]
        if uncited:
            out += '<details><summary>本研究读取的其他申报文件（' + str(len(uncited)) + ' 份）</summary><ul class="plain">'
            for accession in uncited:
                url = self.filings.get(accession, {}).get("url", "")
                out += f'<li><a href="{esc(url, quote=True)}" target="_blank" rel="noopener">{esc(self.filing_name(accession))}</a> <small>{esc(accession)}</small></li>'
            out += "</ul></details>"
        return out + "</section>"


def at_passage(url, text):
    """``url`` opened at the cited passage: browsers scroll to the words after
    ``#:~:text=`` and mark them; one that cannot opens the filing as before."""
    words = str(text or "").split()
    if not url.startswith("http") or "#" in url or len(words) < 4:
        return url
    from urllib.parse import quote

    def part(some):
        return quote(" ".join(some), safe="").replace("-", "%2D")

    return f"{url}#:~:text=" + (part(words) if len(words) <= 12 else f"{part(words[:6])},{part(words[-6:])}")


def valuation_label(row):
    if row["id"] == "valuation:as_of":
        return f"截止日（{row['price_date']}）"
    return f"财年末 {row['basis_period']}"


STYLE = """
:root{--page:#fbfbfa;--raised:#fff;--soft:#f1f3f5;--ink:#1e2a38;--muted:#5a6878;--rule:#e4e8ec;--edge:#c6cfd8;--link:#2a5f94;--amber:#a8763f;--quiet:#b3becb;--mist:#edf3f9;--sage:#eaf3ef;--sand:#f8f3e9;--sagein:#4d7f70;--s1:#2e669c;--s2:#ac7139;--s3:#7664a7;--good:#2f7552;--bad:#a8434a;--warn:#85601f;--mono:"JetBrains Mono",Menlo,Consolas,ui-monospace,monospace;--serif:"Source Han Serif SC","Noto Serif SC","Songti SC","STSong","SimSun",Georgia,"Times New Roman",serif}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:15px/1.8 Geist,"Noto Sans SC",-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;overflow-wrap:anywhere}
main{max-width:1120px;margin:0 auto;padding:36px 28px 96px}
header{display:flex;align-items:center;gap:20px;margin-bottom:0;padding:22px 0 20px;border-top:3px double var(--ink);border-bottom:1px solid var(--ink)}header>.px{width:54px;height:54px;padding:9px;background:var(--mist);color:var(--s1)}
h1,h2,h3{font-family:var(--serif)}h1{font-size:30px;line-height:1.3;margin:0;font-weight:700;letter-spacing:.01em;text-wrap:balance}h1 .ticker{font:500 20px var(--mono);margin-left:14px;color:var(--muted)}
.sheet{counter-reset:sec}h2{display:flex;align-items:center;gap:12px;font-size:21px;line-height:1.4;margin:0 0 16px;padding-bottom:9px;border-bottom:1px solid var(--edge);font-weight:700}h2 .px{width:28px;height:28px;padding:5px;background:var(--mist);color:var(--s1)}section:not(#summary):not(#focus)>h2{counter-increment:sec}section:not(#summary):not(#focus)>h2::after{content:counter(sec);order:-1;min-width:1.1em;font:500 15px var(--mono);color:var(--muted)}
h3{font-size:15px;margin:26px 0 8px}
.meta{color:var(--muted);font-size:13px;display:flex;flex-wrap:wrap;gap:4px 18px;align-items:center;margin-top:6px}
.tag{display:inline-block;padding:0 7px;font-size:12px;line-height:20px;font-weight:600;border:1px solid var(--edge);color:var(--muted)}
.tag.good{color:var(--good);border-color:currentColor}.tag.bad{color:var(--bad);border-color:currentColor}.tag.warn{color:var(--warn);border-color:currentColor}.tag.view{margin-right:8px;border-color:transparent;background:var(--mist);color:var(--link);font-weight:500}
.kpis{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));border-bottom:1px solid var(--ink);margin:0 0 28px}.kpi{padding:14px 12px 12px 0;min-width:0}.kpi+.kpi{padding-left:14px;border-left:1px solid var(--rule)}
.kpi span{display:block;color:var(--muted);font-size:12px;line-height:1.5}.kpi b{display:block;font:600 21px/1.5 var(--mono);letter-spacing:-.02em;white-space:nowrap}.kpi small{display:block;color:var(--muted);font:400 11px/1.5 var(--mono)}
.callout{display:flex;gap:12px;background:var(--sand);padding:12px 16px;margin:0 0 24px;font-size:14px;line-height:1.7}.callout .px{margin-top:3px;color:var(--amber)}.callout ul{margin:2px 0 0;padding-left:18px}
nav{display:flex;gap:0 18px;overflow-x:auto;white-space:nowrap;position:sticky;top:0;z-index:5;background:var(--page);border-bottom:1px solid var(--edge);margin-bottom:36px}
nav a{padding:11px 0;font-size:13.5px;color:var(--muted);text-decoration:none}nav a:hover{color:var(--ink)}nav hr{display:none}
section{margin:0 0 60px;scroll-margin-top:64px}
a{color:var(--link)}a:hover{text-decoration:underline}a:focus-visible,summary:focus-visible{outline:2px solid var(--ink);outline-offset:2px}
.claims{list-style:none;padding:0;margin:0;max-width:50em}.claims li{margin:0 0 14px}.claims .lead{font-weight:650}
#summary .claims,#focus .claims{font:400 16.5px/1.9 var(--serif);max-width:none}#summary,#focus{padding:18px 24px 8px;border-block:1px solid var(--edge);background:linear-gradient(var(--mist),var(--mist)) left/3px 100% no-repeat}#summary>h2,#focus>h2{border:0;padding:0;margin-bottom:10px}#summary>h2 .px,#focus>h2 .px{background:none;padding:0;width:18px;height:18px}
#judgments .claims{counter-reset:j}#judgments .claims>li{counter-increment:j;padding-left:38px;position:relative;margin-bottom:18px}#judgments .claims>li::before{content:counter(j);position:absolute;left:0;top:4px;width:22px;height:22px;border:1px solid var(--edge);font:600 12px/20px var(--mono);text-align:center;color:var(--muted)}
.judgment .verdict{margin-right:8px}.judgment .reason{color:var(--muted);font-size:14px;margin-top:4px}
.reading{background:var(--mist);padding:16px 22px 18px;margin:24px 0 28px;max-width:53em}.reading h3{display:flex;align-items:center;margin:0 0 10px}.reading h3 .px{margin-right:9px;color:var(--s1)}.against{display:flex;gap:9px;margin:8px 0 0;padding:8px 12px;background:var(--sage);font-size:14px;line-height:1.7}.against .px{width:15px;height:15px;margin-top:5px;color:var(--sagein)}.against b{color:var(--sagein)}.reading h3 small{font-weight:400;font-size:12px;color:var(--muted);margin-left:10px}.reading .claims li:last-child{margin-bottom:0}
.table-wrap{overflow-x:auto;border-block:1.5px solid var(--ink);margin:14px 0}table{border-collapse:collapse;width:100%;font-size:13px;line-height:1.5}
th,td{overflow-wrap:normal;padding:8px 12px;border-bottom:1px solid var(--rule);text-align:right;white-space:nowrap}td{font-family:var(--mono);font-size:12.5px}th:first-child,td:first-child{text-align:left;padding-left:0}tbody th:first-child{position:sticky;left:0;background:var(--page);padding-right:16px;white-space:normal;min-width:10em}
thead th{font-weight:500;color:var(--muted);font-size:12px;border-color:var(--ink);vertical-align:bottom;white-space:normal;min-width:5.5em}tr:last-child td,tr:last-child th{border-bottom:0}tbody th{font-weight:500}tbody tr:hover td{background:var(--soft)}
tr.primary th{font-weight:700}tr.primary td{font-weight:600}td small,th small{color:var(--muted);font-weight:400}
.note{color:var(--muted);font-size:13px;line-height:1.7;margin:6px 0;max-width:62em}
.cite{position:relative;display:inline-block;margin-left:6px;cursor:pointer;white-space:nowrap}.cite .mark{padding:1px 6px;border-radius:9px;background:var(--soft);color:var(--muted);font-size:11.5px;line-height:1.5}.cite:hover .mark,.cite:focus-within .mark{background:var(--link);color:var(--page)}.cite:focus{outline:0}.cite:focus-visible .mark{outline:2px solid var(--ink);outline-offset:2px}.cite .nums{display:none}
.cite .card{bottom:100%;max-height:320px;overflow-y:auto;cursor:auto}.cite .card b{margin-top:8px}.cite .card b:first-child{margin-top:0}.cite .card a{display:flex;gap:8px;padding:3px 0;color:var(--link);text-decoration:none}.cite .card a:hover span{text-decoration:underline}.cite .card a span{color:inherit;min-width:0}.cite .card small{margin-left:auto;color:var(--ink);font:400 12px/1.75 var(--mono);white-space:nowrap}.cite .card i{flex:none;min-width:1.6em;color:var(--muted);font:500 12px/1.75 var(--mono);text-align:right}
a.dot{position:relative;display:inline-block;width:5px;height:5px;border:8px solid transparent;margin:-8px -11px -8px -3px;box-sizing:content-box;background:var(--quiet);background-clip:content-box;vertical-align:middle}a.dot:hover{background-color:var(--link)}
.card{display:none;position:absolute;z-index:10;left:50%;bottom:calc(100% + 6px);transform:translateX(-50%);width:320px;max-width:80vw;background:var(--raised);color:var(--ink);border:1px solid var(--edge);box-shadow:0 6px 20px rgba(0,0,0,.14);padding:10px 12px;font:400 13px/1.55 Geist,"Noto Sans SC",-apple-system,"PingFang SC",sans-serif;text-align:left;white-space:normal}
.card b{display:block;margin-bottom:2px}.card span{display:block;color:var(--muted)}.card q,#sources q{display:block;margin-top:6px;color:var(--ink);quotes:"“" "”";font-size:13px}
.cite:hover .card,.cite:focus-within .card,a.dot:hover .card,a.dot:focus .card{display:block}
table.mini{margin-top:6px;font-size:12px;width:auto}table.mini td{padding:2px 6px;border-bottom:1px solid var(--rule);white-space:normal}
#sources ol.groups{list-style:none;padding:0;margin:12px 0}.group{border-top:1px solid var(--edge);padding:14px 0}.gtitle{font-weight:600}.gtitle small{display:block;color:var(--muted);font:400 12px var(--mono)}
.group ul{list-style:none;padding:0;margin:8px 0 0}.group li{display:flex;gap:12px;padding:6px 0;font-size:13.5px;line-height:1.65}.group li:target{background:var(--mist)}.group li>div{min-width:0;overflow-x:auto}
.num{flex:none;width:26px;color:var(--muted);font:500 12px/22px var(--mono);text-align:right}.back{margin-left:8px;font-size:12px}
details{margin-top:12px;color:var(--muted);font-size:13px}summary{padding:6px 0;cursor:pointer}ul.plain{padding-left:18px;font-size:14px}
.periods{display:flex;margin:0 0 20px}.periods a{padding:5px 20px;border:1px solid var(--edge);text-decoration:none;color:var(--muted);font-size:14px}.periods a+a{border-left:0}
@media screen{main:has(#annual:target) #quarters,main:has(#quarters:target) #annual{display:none}
main:has(#annual:target) .periods [href="#annual"],main:has(#quarters:target) .periods [href="#quarters"]{background:var(--ink);color:var(--page)}
.table-wrap a.dot .card{position:fixed;left:auto;right:16px;bottom:16px;transform:none;max-height:40vh;overflow:auto;pointer-events:none}}
@media screen and (min-width:1060px){
.sheet{display:grid;grid-template-columns:148px minmax(0,1fr);column-gap:52px}
nav{display:block;white-space:normal;top:28px;align-self:start;max-height:calc(100vh - 56px);overflow-y:auto;border:0;margin:0}nav a{display:block;padding:5px 0;line-height:1.5}nav hr{display:block;border:0;border-top:1px solid var(--rule);margin:10px 0}section{scroll-margin-top:28px}}
@media(max-width:760px){main{padding:22px 16px 56px}h1{font-size:23px}h1 .ticker{font-size:18px;margin-left:10px}.kpis{grid-template-columns:repeat(3,minmax(0,1fr))}.kpi:nth-child(3n+1){padding-left:0;border-left:0}.kpi:nth-child(n+4){border-top:1px solid var(--rule)}.kpi b{font-size:16px}#summary .claims,#focus .claims{font-size:15.5px}#summary,#focus{padding:14px 14px 4px}header>.px{width:42px;height:42px;padding:6px}.card{position:fixed;left:12px;right:12px;bottom:12px;width:auto;max-width:none;transform:none;max-height:40vh;overflow:auto}.cite .card{bottom:12px;max-height:50vh}.reading{padding:14px 14px 12px}section{margin-bottom:44px}}
@media screen and (prefers-color-scheme:dark){:root{--page:#17191c;--raised:#23272c;--soft:#22262b;--ink:#dfe4e9;--muted:#9aa6b2;--rule:#292e34;--edge:#414952;--link:#8db6de;--amber:#cd9a61;--quiet:#566170;--mist:#1d2732;--sage:#1c2926;--sand:#2a2620;--sagein:#86b5a5;--s1:#5890ca;--s2:#c0834b;--s3:#8b79be;--good:#7fbf9d;--bad:#dd8d90;--warn:#d6b06f}}
@media print{:root{--page:#fff}*{print-color-adjust:exact;-webkit-print-color-adjust:exact}@page{size:A4;margin:16mm}main{padding:0;max-width:none}body{font-size:10pt}nav,.periods,.back,a.dot{display:none}.card,.cite .mark{display:none!important}.cite{margin-left:2px}.cite .nums{display:inline;font:500 7.5pt/1 var(--mono);vertical-align:super;white-space:normal}
h1,h2,h3,thead{break-after:avoid}tr,.claims li,.group li,.kpis,.reading li{break-inside:avoid}section{margin-bottom:28px}
thead{display:table-header-group}.table-wrap,.group li>div{overflow:visible}th,td,thead th{font-size:8pt;white-space:normal;padding:3px;min-width:0}tbody th:first-child{position:static}
details::details-content{display:block;content-visibility:visible}#sources{break-before:page}.kpi b{font-size:13pt}}
"""


def _section(title, anchor, inner):
    return f'<section id="{anchor}"><h2>{charts.icon(anchor)}{esc(title)}</h2>{inner}</section>'


# "收入增长已放缓：…" opens with what the sentence is about; a figure or a
# second clause before the colon means it does not.
_LEAD = re.compile(r"^([^：:，。；,;\d]{2,18}：)(?=.)")


def claim_text(text):
    lead = _LEAD.match(text)
    return f'<span class="lead">{esc(lead[1])}</span>{esc(text[lead.end():])}' if lead else esc(text)


def _counter(item, sources):
    """The evidence against a conclusion the verifier disputed, under it."""
    counter = item.get("counter")
    return f'<div class="against">{charts.icon("counter")}<div><b>反面证据：</b>{esc(counter["text"])}{sources.cite(counter["sources"])}</div></div>' if counter else ""


def _claim_list(claims, sources, mark=False):
    return '<ul class="claims">' + "".join(
        f"<li>{'<span class=\"tag view\">分析</span>' if mark and c.get('view') else ''}{claim_text(c['text'])}{sources.cite(c['sources'])}{_counter(c, sources)}</li>" for c in claims
    ) + "</ul>"


# Said where a part is missing because its check never finished, not because it failed.
UNFINISHED = '<p class="note">这一节的核验没有做完，所以没有交付。在结果卡点“补核待办并生成新版本”，会接着把它做完。</p>'


def render_claims(claims, sources, *, inline=False, unfinished=False):
    """The facts of a part, then what the writer reads into them, set apart."""
    if not claims:
        return UNFINISHED if unfinished else '<p class="note">这一节没有通过出处核验的分析。</p>'
    if inline:
        return _claim_list(claims, sources, mark=True)
    facts, views = [c for c in claims if not c.get("view")], [c for c in claims if c.get("view")]
    out = _claim_list(facts, sources) if facts else ""
    if views:
        out += f'<div class="reading"><h3>{charts.icon("reading")}分析<small>研究员依据所引事实的推断，不是公司的说法</small></h3>{_claim_list(views, sources)}</div>'
    return out


def render_judgments(judgments, sources, *, unfinished=False):
    items = judgments["items"]
    if not items and unfinished:
        return _section("核心判断", "judgments", UNFINISHED)
    if not items:
        return _section("核心判断", "judgments", '<p class="note">本次没有形成有证据支持的核心判断。</p>')
    out = '<p class="note">以下是研究提出的判断建议，在结果卡片中逐条采纳后才成为正式判断。</p><ul class="claims">'
    for item in items:
        if item["kind"] == "new":
            out += f'<li class="judgment">{claim_text(item["statement"])}{sources.cite(item["sources"])}{_counter(item, sources)}</li>'
            continue
        name, tone = VERDICTS.get(item["verdict"], (item["verdict"], "muted"))
        if not item.get("sources"):
            name, tone = "待核实", "warn"
        statement = item.get("proposed_statement") or item["statement"]
        out += (
            f'<li class="judgment"><span class="tag {tone} verdict">{name}</span>{esc(statement)}'
            f'<div class="reason">理由：{esc(item["reason"])}{sources.cite(item["sources"])}</div>'
        )
        if statement != item["statement"]:
            out += f'<details><summary>上版判断</summary>{esc(item["statement"])}</details>'
        out += "</li>"
    return _section("核心判断", "judgments", out + "</ul>")


def render_annual(rows, observations, sources, *, financial=False, anomalies=(), kind=None):
    if not rows:
        return _section("年度财务数据", "annual", '<p class="note">截止日前没有可核实的年度数据。</p>')
    from .core import INDUSTRY_MEASURES, INDUSTRY_METRICS, INDUSTRY_NOT_APPLICABLE, NOT_FOR_FINANCIALS, measure_inputs

    kind = kind or ("bank" if financial else "general")
    financial = kind != "general"
    shown_industry = set(INDUSTRY_METRICS.get(kind, ())) | set(INDUSTRY_MEASURES.get(kind, ()))
    not_for_kind = set(INDUSTRY_NOT_APPLICABLE.get(kind, ())) or set(NOT_FOR_FINANCIALS if financial else ())

    refs = {}
    for o in observations:
        refs.setdefault((o["end"], o["metric"]), []).append(o["source_id"])
    out = '<p class="note">金额单位：' + unit() + '；比率为百分比。数字旁的小圆点可查看来源申报。毛利润在公司没有直接披露时为收入减营业成本。</p><div class="table-wrap"><table><thead><tr><th>指标</th>' + "".join(f"<th>{esc(r['period'])}</th>" for r in rows) + "</tr></thead><tbody>"
    for key in ANNUAL_FIELDS:
        if key in INDUSTRY_ROWS and key not in shown_industry:
            continue
        not_applicable = key in not_for_kind
        if not not_applicable and all(r.get(key) is None for r in rows) and key not in BASE_ROWS:
            continue  # an extra measure the company never reports
        name = cash_label(ref for r in rows for ref in refs.get((r["period"], key), [])) if key == "cash" else METRIC_NAMES[key]
        out += f"<tr><th>{name}</th>"
        for r in rows:
            if not_applicable:
                out += "<td>不适用</td>"
                continue
            ids = [i for m in measure_inputs(key, r, DERIVED_INPUTS.get(key, (key,))) for i in refs.get((r["period"], m), [])]
            out += f"<td>{value_text(key, r.get(key))}{sources.dot(ids) if r.get(key) is not None else ''}</td>"
        out += "</tr>"
    out += "</tbody></table></div>"
    if anomalies:
        out += "<h3>需要注意的异常</h3><ul class=\"plain\">" + "".join(
            f"<li>{esc(METRIC_NAMES.get(a['metric'], a['metric']))}：{esc(a['previous_period'])} 财年 {money(a['previous'])} 亿 → "
            f"{esc(a['period'])} 财年 {money(a['value'])} 亿（{a['change']:+.0%}）。原因见“财务趋势”。</li>"
            for a in anomalies
        ) + "</ul>"
    return _section("年度财务数据", "annual", out)


# Rows shown even when empty: the core line items and measures.
BASE_ROWS = {"revenue", "net_income", "assets", "liabilities", "equity", "operating_cashflow", "capex", "free_cashflow", "net_margin", "revenue_growth", "debt_ratio", "cash_conversion"}


# Columns of one reconciliation the report shows; the workbook holds them all.
MAX_ADJUSTED_COLUMNS = 6


def render_adjustments(data, sources):
    """The company's own reconciliations, as printed, each figure linked to its
    filing. Nothing here is calculated by the program but the check itself."""
    from .adjustments import main_ones, shown, unit_of

    currency = unit().replace("亿", "")
    items = main_ones(data)
    unmatched = data.get("unmatched") or []
    if not items:
        text = "公司的业绩新闻稿和年报、季报正文里没有找到非 GAAP 调节表（公司未披露，或以其他形式披露）。" if not unmatched else "找到了非 GAAP 调节表，但程序没能把它们逐行核对上，所以不在这里列出数字。"
        inner = f'<p class="note">{text}</p>'
    else:
        inner = (
            '<p class="note">下列数字和名称都取自公司自己的调节表，程序只检查各行相加是否等于调整后数值、起始数值是否与 XBRL 申报值一致，没有自行加回任何项目。'
            "股权激励、摊销等项目可能每年都发生，不应一概看作一次性项目。完整列表见 Excel 的 Adjustments 工作表。</p>"
        )
    for item in items:
        whole = [i for i, c in enumerate(item["columns"]) if not c["part"]] or list(range(len(item["columns"])))
        picked = whole[:MAX_ADJUSTED_COLUMNS]
        columns = [item["columns"][i] for i in picked]
        units = list(dict.fromkeys(unit_of(c, currency) for c in columns))
        inner += f"<h3>{esc(item['from'])} → {esc(item['to'])}</h3>"
        inner += f'<p class="note">{esc(sources.filing_name(item["accession"]))}；单位：{esc("、".join(units))}'
        agreed = sum(c["xbrl"]["status"] == "agrees" for c in columns)
        inner += f"；{agreed} 列的起始数值与 XBRL 一致" if agreed else ""
        inner += '。</p><div class="table-wrap"><table><thead><tr><th>公司列示的项目</th>' + "".join(f"<th>{esc(c['heading'] or c['measure'])}</th>" for c in columns) + "</tr></thead><tbody>"
        for line in item["lines"]:
            name = ("减：" if line["role"] == "adjustment" and line["sign"] < 0 else "") + line["label"]
            strong = line["role"] in ("start", "end", "subtotal")
            inner += f"<tr><th>{'<b>' if strong else ''}{esc(name)}{'</b>' if strong else ''}</th>"
            for i, column in zip(picked, columns):
                value, cell = line["values"][i], line["cells"][i]
                inner += f"<td>{'—' if value is None or not cell else shown(value, column) + sources.dot([cell])}</td>"
            inner += "</tr>"
        inner += "</tbody></table></div>"
    if unmatched:
        inner += '<h3>没有核对上的调节表</h3><ul class="plain">' + "".join(
            f'<li>{esc(m["measure"])}：{esc(m["reason"])}（<a href="{esc(sources.filings.get(m["accession"], {}).get("url", ""), quote=True)}" target="_blank" rel="noopener">{esc(sources.filing_name(m["accession"]))}</a>）</li>'
            for m in unmatched[:8]
        ) + "</ul>"
    return _section("公司披露的非 GAAP 调整", "adjustments", inner)


def render_quarters(series, sources):
    quarters = (series or {}).get("quarters") or []
    if not quarters:
        return _section("季度数据", "quarters", '<p class="note">截止日前没有可核实的季度数据。</p>')
    out = (
        f'<p class="note">最近 {len(quarters)} 个财季，金额单位：{unit()}。带 † 的数值由累计数相减得出（例如第四季度 = 全年 − 前三季度），其余为申报中的单季数值。</p>'
        '<div class="table-wrap"><table><thead><tr><th>指标</th>'
        + "".join(f"<th>{esc(q['label'])}<br><small>{esc(q['end'])}</small></th>" for q in quarters)
        + "</tr></thead><tbody>"
    )
    for metric in QUARTER_FIELDS:
        out += f"<tr><th>{METRIC_NAMES[metric]}</th>"
        for q in quarters:
            value = q["values"].get(metric)
            if not value:
                out += "<td>—</td>"
                continue
            mark = " †" if value["basis"] == "derived" else ""
            out += f"<td>{money(value['value'])}{mark}{sources.dot(value['sources'])}</td>"
        out += "</tr>"
    out += "</tbody></table></div>"
    notes = [
        f"{METRIC_NAMES.get(r['metric'], r['metric'])}（{r['end']}）：后续申报将 {money(r['from'])} 亿修订为 {money(r['to'])} 亿"
        for r in series.get("revisions", [])
    ] + list(series.get("notes", []))
    if notes:
        out += '<h3>修订与口径说明</h3><ul class="plain">' + "".join(f"<li>{esc(n)}</li>" for n in notes) + "</ul>"
    return _section("季度数据", "quarters", out)


def render_peer_table(peers, sources):
    from .core import CURRENCY, currency_name

    fields = ["revenue", "revenue_growth", "gross_margin", "operating_margin", "net_margin", "free_cashflow", "roe", "cash_conversion", "debt_ratio"]
    out = (
        '<p class="note">每家公司取研究区间内最近一个财年，口径相同。金额单位：亿（各公司自己的报告币种，本公司为' + currency_name(CURRENCY.get()) + '；未换算的金额不可直接横比）。</p><div class="table-wrap"><table><thead><tr><th>公司</th><th>财年末</th>'
        + "".join(f"<th>{_short(f)}</th>" for f in fields)
        + "<th>市盈率</th><th>市销率</th></tr></thead><tbody>"
    )
    for company in peers["companies"]:
        if company.get("missing"):
            out += f'<tr><th>CIK {esc(company["cik"])}</th><td colspan="{len(fields) + 3}">数据没有取到</td></tr>'
            continue
        cls = ' class="primary"' if company.get("primary") else ""
        out += f"<tr{cls}><th>{esc(company['name'])}</th><td>{esc(company.get('period') or '—')}</td>"
        for f in fields:
            value = company["values"].get(f)
            out += f"<td>{value_text(f, value)}{sources.dot(company['sources'].get(f, [])) if value is not None else ''}</td>"
        market = company.get("valuation") or {}
        for key in ("pe", "ps"):
            out += f"<td>{multiple(market.get(key))}{sources.dot(market.get('sources', [])) if market.get(key) is not None else ''}</td>"
        out += "</tr>"
    return out + "</tbody></table></div>"


def render_valuation_table(valuation, sources):
    if not valuation.get("rows"):
        return f'<p class="note">{esc(gap_text("Valuation unavailable: " + (valuation.get("reason") or "没有可用的股价")))}</p>'
    out = (
        '<p class="note">股价取当日实际成交收盘价（已还原拆股），股数取公司在申报封面披露的流通股数。市盈率、市销率按对应财年的净利润和收入计算；EV = 市值 + 债务 − 现金，EV/EBITDA 用同一财年的 EBITDA；截止日一行用最近一个财年。金额单位：' + unit() + '。</p>'
        '<div class="table-wrap"><table><thead><tr><th>时点</th><th>股价（美元）</th><th>流通股（亿股）</th><th>市值</th><th>市盈率</th><th>市销率</th><th>自由现金流收益率</th><th>EV/EBITDA</th></tr></thead><tbody>'
    )
    for row in valuation["rows"]:
        out += (
            f"<tr><th>{esc(valuation_label(row))}</th><td>{row['price']:,.2f}{sources.dot(row['sources'][:1])}</td>"
            f"<td>{row['shares'] / 1e8:,.2f}{sources.dot(row['sources'][1:2])}</td><td>{money(row['market_cap'])}</td>"
            f"<td>{multiple(row.get('pe'))}</td><td>{multiple(row.get('ps'))}</td>"
            f"<td>{'—' if row.get('fcf_yield') is None else format(row['fcf_yield'], '.1%')}</td>"
            f"<td>{multiple(row.get('ev_ebitda'))}</td></tr>"
        )
    out += "</tbody></table></div>"
    if valuation.get("splits"):
        out += '<p class="note">期间拆股：' + "；".join(f"{s['date']}（1 拆 {s['ratio']:g}）" for s in valuation["splits"]) + "</p>"
    return out


def render_comparison(comparison):
    base, summary, headline = comparison["base"], comparison["summary"], comparison["headline"]
    out = (
        f'<p>与截止 {esc(str(base.get("as_of")))} 的上一版相比：新增申报 <b>{summary["new_filings"]}</b> 份，数值修订 <b>{summary["revisions"]}</b> 项，'
        f'新增期间数值 <b>{summary["new_periods"]}</b> 项，无法直接比较 <b>{summary["incomparable"]}</b> 项。</p>'
    )
    if comparison["new_filings"]:
        out += '<ul class="plain">' + "".join(
            f'<li><a href="{esc(f["url"] or "", quote=True)}" target="_blank" rel="noopener">{esc(f["form"] or "")}（报告期 {esc(str(f["report_date"]))}）</a>，SEC 接受于 {esc(str(f["accepted"])[:10])}</li>'
            for f in comparison["new_filings"]
        ) + "</ul>"
    added = [r for r in comparison["changes"] if r["kind"] == "new_period"]
    if added:
        out += '<h3>新增期间 · ' + unit() + '</h3><div class="table-wrap"><table><thead><tr><th>期间</th><th>项目</th><th>本版</th></tr></thead><tbody>'
        for row in sorted(added, key=lambda r: r["end"], reverse=True):
            label = row.get("label") or row["end"]
            out += f'<tr><th>{esc(label)}</th><td>{esc(METRIC_NAMES.get(row["metric"], row["metric"]))}</td><td>{money(row.get("to"))}</td></tr>'
        out += "</tbody></table></div>"
    out += f'<div class="table-wrap"><table><thead><tr><th>最新财年</th><th>上一版（{esc(str(headline["base_period"]))}）</th><th>本版（{esc(str(headline["period"]))}）</th></tr></thead><tbody>'
    for key in ("revenue", "net_income", "operating_cashflow", "free_cashflow", "net_margin", "revenue_growth", "debt_ratio", "cash_conversion"):
        value = headline["values"].get(key, {})
        out += f"<tr><th>{METRIC_NAMES[key]}</th><td>{value_text(key, value.get('from'))}</td><td>{value_text(key, value.get('to'))}</td></tr>"
    out += "</tbody></table></div>"
    listed = [c for c in comparison["changes"] if c["kind"] != "new_period"][:40]
    if listed:
        kinds = {"revision": "修订", "incomparable": "不可比"}
        out += '<h3>修订与不可比项目</h3><ul class="plain">'
        for change in listed:
            text = f"{kinds.get(change['kind'], change['kind'])} · {METRIC_NAMES.get(change['metric'], change['metric'])} · {change['end']}（{'年度' if change['scope'] == 'annual' else '季度'}）"
            if change.get("from") is not None:
                text += f"：{money(change['from'])} 亿"
                if change.get("to") is not None:
                    text += f" → {money(change['to'])} 亿"
            if change.get("reason"):
                text += f"；{change['reason']}"
            out += f"<li>{esc(text)}</li>"
        out += "</ul>"
    return out


def kpis(rows, valuation, kind):
    """The six readings a reader looks for first, each beside the year before."""
    if not rows:
        return ""
    latest, before = rows[-1], rows[-2] if len(rows) > 1 else {}

    def amount(value):
        return money(value) + " 亿" if value is not None else "—"

    cards = [
        (f"营业收入（{fiscal_year(latest['period'])} 财年）", amount(latest.get("revenue")), before.get("revenue") is not None and "上年 " + money(before["revenue"])),
        *(
            (METRIC_NAMES[key], value_text(key, latest.get(key)), before.get(key) is not None and "上年 " + value_text(key, before[key]))
            for key in ("revenue_growth", "net_margin")
        ),
    ]
    if kind == "general":
        cards.append(("自由现金流", amount(latest.get("free_cashflow")), before.get("free_cashflow") is not None and "上年 " + money(before["free_cashflow"])))
    else:  # cash flow does not measure a bank or an insurer
        cards.append(("ROE", value_text("roe", latest.get("roe")), before.get("roe") is not None and "上年 " + value_text("roe", before["roe"])))
    priced = (valuation or {}).get("rows", [])
    now = next((r for r in priced if r["id"] == "valuation:as_of"), None)
    if now:
        year_end = next((r for r in reversed(priced) if r["id"] != "valuation:as_of"), {})
        cards.append(("市值（截止日）", money(now["market_cap"]) + " 亿", "收盘 " + now["price_date"]))
        cards.append(("市盈率（截止日）", multiple(now.get("pe")), year_end.get("pe") is not None and "财年末 " + multiple(year_end["pe"])))
    return '<div class="kpis">' + "".join(f"<div class=\"kpi\"><span>{esc(k)}</span><b>{esc(v)}</b><small>{esc(note or '')}</small></div>" for k, v, note in cards) + "</div>"


# The rates a kind of company is read by, in the order the figure draws them.
RATE_LINES = {
    "general": ("gross_margin", "operating_margin", "net_margin"),
    "bank": ("efficiency_ratio", "net_margin", "roe"),
    "lender": ("efficiency_ratio", "net_margin", "roe"),
    "broker": ("efficiency_ratio", "net_margin", "roe"),
    "insurance": ("loss_ratio", "net_margin", "roe"),
}


def _short(key):
    return METRIC_NAMES[key].split("（")[0]


def trend_figures(rows, quarters, kind):
    """Revenue, the rates the business is read by, the recent quarters and cash."""
    years = [str(fiscal_year(r["period"])) for r in rows]

    def amounts(source, key):
        return [None if r.get(key) is None else r[key] / 1e8 for r in source]

    def percent(value):
        return f"{value:.1f}%"

    def shown(value):
        return money(value * 1e8)

    rates = [(_short(k), [None if r.get(k) is None else r[k] * 100 for r in rows], i) for i, k in enumerate(RATE_LINES.get(kind, RATE_LINES["general"]), 1)]
    found = [
        charts.columns("营业收入", f"{unit()}，按财年", years, amounts(rows, "revenue"), show=shown),
        charts.lines("利润率" if kind == "general" else "主要比率", "按财年", years, rates, unit="%", show=percent),
    ]
    if kind == "general":
        found.append(charts.lines("现金流", f"{unit()}，按财年", years, [(_short(k), amounts(rows, k), i) for i, k in enumerate(("operating_cashflow", "capex", "free_cashflow"), 1)], show=shown, zero=True))
        found.append(charts.lines("净债务", f"{unit()}，财年末，负数为净现金", years, [(_short("net_debt"), amounts(rows, "net_debt"), 1)], show=shown, zero=True))
    recent = (quarters or {}).get("quarters") or []
    if len(recent) >= 4:
        flat = [{k: (v or {}).get("value") for k, v in q["values"].items()} for q in recent]
        labels = [q["label"].replace("FY", "") for q in recent]
        # Every other quarter is named, counted back from the latest.
        axis = [label[2:].replace(" ", "") if (len(labels) - 1 - i) % 2 == 0 else "" for i, label in enumerate(labels)]
        for key in ("revenue", "net_income"):
            found.append(charts.lines(f"季度{_short(key)}", f"{unit()}，最近 {len(recent)} 个财季", labels, [(_short(key), amounts(flat, key), 1)], show=shown, axis=axis))
    return _figures(found)


def _figures(found):
    found = [f for f in found if f]
    return '<div class="figs">' + "".join(found) + "</div>" if found else ""


def peer_figures(peers, kind):
    def of(company, key):
        value = (company.get("values") or {}).get(key)
        return value if value is not None else (company.get("valuation") or {}).get(key)

    companies = [c for c in peers["companies"] if not c.get("missing")]
    found = []
    for key, title, show in (
        ("revenue_growth", "收入增长率", lambda v: f"{v:.1%}"),
        ("operating_margin", "营业利润率", lambda v: f"{v:.1%}") if kind == "general" else ("roe", "ROE", lambda v: f"{v:.1%}"),
        ("net_margin", "净利率", lambda v: f"{v:.1%}"),
        ("debt_ratio", "资产负债率", lambda v: f"{v:.1%}"),
        ("pe", "市盈率", multiple),
        ("ps", "市销率", multiple),
    ):
        found.append(charts.ranked(title, "最近财年" if key not in ("pe", "ps") else "截止日股价", [(short_name(c["name"]), of(c, key), bool(c.get("primary"))) for c in companies], show=show))
    return _figures(found)


def short_name(name):
    """A filer's name without its legal form and state suffix, for a figure's labels."""
    plain = re.sub(r"\s*/[A-Z]{2,3}/?\s*$", "", name)
    plain = re.sub(r"[,.]?\s+(?:INC|CORP|CORPORATION|CO|LTD|LLC|PLC|N\.?V|S\.?A|HOLDINGS?|COMPANY|GROUP|INCORPORATED)\.?$", "", plain, flags=re.I)
    if not plain.isupper() or len(plain) <= 5:
        return plain
    return " ".join(w if len(w) <= 3 or not w.isalpha() else w.capitalize() for w in plain.split())


def valuation_figures(valuation):
    rows = valuation.get("rows") or []
    labels = [f"{fiscal_year(r['basis_period'])} 财年末" if r["id"] != "valuation:as_of" else f"截止日 {r['price_date']}" for r in rows]
    axis = [str(fiscal_year(r["basis_period"])) if r["id"] != "valuation:as_of" else "截止日" for r in rows]
    return _figures([
        charts.lines(title, "财年末与截止日", labels, [(title, [r.get(key) if key != "fcf_yield" or r.get(key) is None else r[key] * 100 for r in rows], 1)], show=show, axis=axis, unit="%" if key == "fcf_yield" else "")
        for key, title, show in (("pe", "市盈率", multiple), ("ps", "市销率", multiple), ("ev_ebitda", "EV/EBITDA", multiple), ("fcf_yield", "自由现金流收益率", lambda v: f"{v:.1f}%"))
    ])


def price_figure(valuation):
    history = (valuation or {}).get("history") or []
    marks = [(r["price_date"], f"市盈率 {multiple(r.get('pe'))}，市销率 {multiple(r.get('ps'))}") for r in (valuation or {}).get("rows", [])]
    return charts.price_line(history, marks, note="美元，月末收盘，按最新股本还原拆股；赭色方块是估值取价日")


def load_peer_filings(root, peers):
    """Accession -> filing details for every peer's sources."""
    found = {}
    for company in (peers or {}).get("companies", []):
        if company.get("primary") or company.get("missing"):
            continue
        path = root / "peers" / company["cik"] / "sources.json"
        if path.is_file():
            for s in json.loads(path.read_text()):
                found[s["id"]] = {"url": s.get("url"), "form": s.get("form"), "report_date": s.get("reportDate"), "accepted": s.get("acceptanceDateTime"), "company": company.get("name")}
        for accession, url in (company.get("filings") or {}).items():
            found.setdefault(accession, {"url": url, "company": company.get("name")})
    return found


def _load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None


SECTION_NAMES = {**dict(SECTION_TITLES), "judgments": "核心判断", "reviews": "判断复核", "summary": "执行摘要", "focus": "研究重点"}


def _unit_name(key):
    base = re.sub(r"\d+$", "", str(key).replace(" (revised)", ""))
    return SECTION_NAMES.get(base, SECTION_NAMES.get(key, key))


def _pending_name(key, quality):
    """A part still open, with the items its text does not tell, if only some are missing."""
    items = [i for i in (quality.get("coverage") or {}).get(key) or [] if i.get("applicable")]
    lacking = [i["label"] for i in items if i.get("covered") is False]
    return SECTION_NAMES.get(key, key) + (f"（没写到：{'；'.join(lacking)}）" if lacking and len(lacking) < len(items) else "")


def statement_check(found) -> list[str]:
    """How many of the annual and quarterly figures stand on the company's own statements."""
    if not found or not found.get("read"):
        return []
    rows = [f"年度数据里，{found.get('stated', 0)} 个数已对回公司正式报表（资产负债表、利润表、现金流量表）上的同一行。"]
    if noted := found.get("noted"):
        names = dict.fromkeys(metric_name(x.split(":")[0]) for x in noted)
        rows.append(f"另有 {len(noted)} 个数不在正式报表上，取自附注或公司的汇总披露：{'、'.join(names)}。")
    for metric, tags in (found.get("corrected") or {}).items():
        rows.append(f"{metric_name(metric)}：" + ("标准标签指向了报表上的另一行，已改用公司报表里的这一行。" if tags else "公司报表没有单列这一项，不采用附注里相近的数。"))
    if redated := found.get("redated"):
        rows.append(f"{'、'.join(dict.fromkeys(metric_name(x.split(':')[0]) for x in redated))}：年报的申报数据把全年数的日期标成了最后一季，已按全年数读取。")
    if quarters := found.get("quarters"):
        rows.append(f"季度数据里，{quarters.get('stated', 0)} 个数已对回季报和年报的正式报表；公司没有单独披露的季度由累计数相减得出，核对的是相减的两个数。")
        for key, said in (("replaced", "申报数据里的数不在正式报表上，已改用报表上的数"), ("noted", "不在正式报表上，取自附注或权益变动表")):
            if items := quarters.get(key):
                rows.append(f"另有 {len(items)} 个季度数{said}：{'、'.join(dict.fromkeys(metric_name(x.split(':')[0]) for x in items))}。")
        if unread := quarters.get("unread"):
            rows.append(f"有 {len(unread)} 份季报的报表页没有取到，其中的数没有核对。")
    return rows


def render_quality(quality, statements=None):
    """核对说明: how the text was checked, and what the checks removed."""
    if not quality:
        return ""
    rows = statement_check(statements)
    numbers = quality.get("numbers") or {}
    if numbers.get("checked"):
        rows.append(f"正文中的 {numbers['checked']} 个数字逐一与所引用的数值核对，{numbers.get('matched', 0)} 个一致。")
    if quality.get("first_issues") is not None:
        rows.append(
            f"初稿经程序核对和核验员逐句核对，共发现 {quality['first_issues']} 处问题，"
            f"已退回作者修改（{len(quality.get('revised') or [])} 个部分改过）。"
        )
    differences = set()
    for calc in quality.get("calculations", []):
        for value in calc.get("reported", {}).values():
            if calc["value"] != value:
                differences.add(
                    f'{calc["start"]} 至 {calc["end"]} 的{METRIC_NAMES.get(calc["metric"], calc["metric"])}'
                    f'按季相加为 {hundred_millions(calc["value"])} {unit()}，申报累计为 {hundred_millions(value)} {unit()}。'
                )
    rows.extend(sorted(differences))
    removed = quality.get("removed") or []
    if removed:
        rows.append(f"修改后仍未通过核对、因此删除的分析 {len(removed)} 条：")
    dropped = (quality.get("editor") or {}).get("drop") or []
    items = "".join(
        f"<li>{esc(_unit_name(r.get('section')))}：{esc(r.get('text'))}（{esc(r.get('reason'))}）</li>" for r in removed
    )
    if dropped:
        rows.append(f"主编通读后删除的重复或矛盾句子 {len(dropped)} 条。")
        items += "".join(
            f"<li>{esc(_unit_name(r.get('section')))}：{esc(r.get('text'))}（{esc(r.get('reason'))}）</li>" for r in dropped
        )
    conflicts = (quality.get("editor") or {}).get("judgment_conflicts") or []
    for c in conflicts:
        status = "已修正并复核" if c.get("id") in quality["editor"].get("corrected", []) else "待核实"
        rows.append(f"原稿判断 {c.get('id')} 与正文不一致（{status}）：{c.get('reason')}")
    for key, missing in (quality.get("uncovered") or {}).items():
        rows.append(f"「{_unit_name(key)}」没有覆盖：{'；'.join(m.replace('没有覆盖：', '') for m in missing)}。")
    unchecked = quality.get("unchecked") or []
    if unchecked:
        rows.append("以下部分未经核验员核对：" + "、".join(_unit_name(u) for u in unchecked) + "。")
    if not rows:
        return ""
    inner = '<ul class="plain">' + "".join(f"<li>{esc(r)}</li>" for r in rows) + "</ul>"
    if items:
        inner += f'<details><summary>删除的句子</summary><ul class="plain">{items}</ul></details>'
    return _section("核对说明", "quality", inner)


def build_sources(root, *, company, observations, sources_list, quarters, peers, valuation, paragraphs):
    """Every citable ID of a research folder, resolvable to words."""
    filings = {
        s["id"]: {"url": s.get("url"), "form": s.get("form"), "report_date": s.get("reportDate"), "accepted": s.get("acceptanceDateTime"), "company": company}
        for s in sources_list
    }
    for accession, filing in load_peer_filings(root, peers).items():
        filings.setdefault(accession, filing)
    facts = {o["source_id"]: {k: o.get(k) for k in ("metric", "end", "value", "accession", "derived")} for o in observations}
    for q in (quarters or {}).get("quarters", []):
        for metric, value in q["values"].items():
            for part in value["parts"]:
                facts.setdefault(part["source_id"], {"metric": metric, "end": part["end"], "value": part["value"], "accession": part["accession"]})
    for company_entry in (peers or {}).get("companies", []):
        if company_entry.get("primary") or company_entry.get("missing"):
            continue
        path = root / "peers" / company_entry["cik"] / "observations.json"
        if path.is_file():
            for o in json.loads(path.read_text()):
                facts.setdefault(o["source_id"], {"metric": o["metric"], "end": o["end"], "value": o["value"], "accession": o["accession"]})
    sources = Sources(
        company,
        filings,
        facts,
        paragraphs,
        {p["id"]: p for p in (valuation or {}).get("prices", [])},
        {r["id"]: r for r in (valuation or {}).get("rows", [])},
    )
    return sources


def render(root, *, spec, company, rows, observations, sources_list, checks, analysis, quarters, peers, valuation, judgments, comparison, paragraphs):
    sources = build_sources(
        root,
        company=company,
        observations=observations,
        sources_list=sources_list,
        quarters=quarters,
        peers=peers,
        valuation=valuation,
        paragraphs=paragraphs,
    )
    from .core import industry_kind, is_financial, research_industry

    snapshot = _load_json(root / "snapshot.json") if root is not None else None
    kind = research_industry(root) if root is not None else industry_kind((snapshot or {}).get("sic"))
    quality = (_load_json(root / "quality.json") if root is not None else None) or {}
    state_name, tone = STATES.get(checks["state"], (checks["state"], "muted"))
    if quality.get("pending") and checks["state"] == "partial":
        state_name, tone = "部分交付", "warn"
    period = f"研究区间 {spec.start} 至 {spec.as_of}" if spec.start else f"截止日 {spec.as_of}"
    ticker = (valuation or {}).get("ticker")
    head = (
        f"<header>{charts.icon('trends')}<div><h1>{esc(company)}"
        + (f'<span class="ticker">{esc(ticker)}</span>' if ticker else "")
        + f"</h1><div class=\"meta\"><span class=\"tag {tone}\">{esc(state_name)}</span>"
        + f"<span>CIK {esc(spec.cik)}</span><span>{esc(period)}</span><span>数据来源：SEC EDGAR 申报文件</span></div></div>"
        + "</header>" + kpis(rows, valuation, kind) + price_figure(valuation)
    )
    gaps = [gap_text(g) for g in checks["gaps"]]
    callout = '<div class="callout">' + charts.icon("risks") + '<div><b>阅读前请注意</b><ul>' + "".join(f"<li>{esc(g)}</li>" for g in gaps) + "</ul></div></div>" if gaps else ""
    pending = quality.get("pending") or []
    if pending:
        callout += '<div class="callout">' + charts.icon("gaps") + '<div><a href="#quality">部分交付 · 待核实</a>　' + esc("、".join(_pending_name(k, quality) for k in pending)) + '</div></div>'
    body = ""
    if analysis.get("focus") and spec.focus:
        body += _section(f"研究重点：{spec.focus}", "focus", render_claims(analysis["focus"], sources, inline=True))
    if analysis.get("summary"):
        body += _section("执行摘要", "summary", render_claims(analysis["summary"], sources, inline=True))
    for key, title in SECTION_TITLES:
        if key == "business":
            if judgments is not None:
                body += render_judgments(judgments, sources, unfinished="judgments" in pending)
        claims = analysis.get(key)
        if key == "changes":
            if comparison is None and not claims:
                continue
            inner = render_claims(claims or [], sources) if claims else ""
            if comparison is not None:
                inner += render_comparison(comparison)
            body += _section(title, key, inner)
        elif key == "peers":
            if not peers:
                continue
            body += _section(title, key, peer_figures(peers, kind) + (render_claims(claims, sources) if claims else "") + render_peer_table(peers, sources))
        elif key == "valuation":
            if not valuation:
                continue
            body += _section(title, "valuation", valuation_figures(valuation) + (render_claims(claims, sources) if claims else "") + render_valuation_table(valuation, sources))
        else:
            figures = trend_figures(rows, quarters, kind) if key == "trends" else ""
            body += _section(title, key, figures + render_claims(claims or [], sources, unfinished=key in pending))
    body += '<div class="periods"><a href="#annual">年度</a><a href="#quarters">季度</a></div>'
    body += render_annual(
        rows,
        observations,
        sources,
        financial=is_financial((snapshot or {}).get("sic")),
        kind=kind,
        anomalies=(_load_json(root / "anomalies.json") if root is not None else None) or [],
    )
    body += render_quarters(quarters, sources)
    adjusted = _load_json(root / "adjustments.json") if root is not None else None
    if adjusted is not None:  # a research made before they were read has none
        body += render_adjustments(adjusted, sources)
    body += render_quality(quality, (snapshot or {}).get("statements"))
    if quality.get("calculations"):
        lines = []
        for calc in quality["calculations"]:
            parts = " + ".join(f'{p["end"]}（{p["value"]:,}）' for p in calc["parts"])
            refs = [r for p in calc["parts"] for r in p["sources"]]
            lines.append(f'<li>{esc(calc["display"])} · {esc(METRIC_NAMES.get(calc["metric"], calc["metric"]))}，美元<br>{esc(parts)} = {calc["value"]:,}{sources.cite(refs)}</li>')
        body += _section("季度合计依据", "calculations", "<ul>" + "".join(lines) + "</ul>")
    if gaps:
        body += _section("资料缺口", "gaps", '<ul class="plain">' + "".join(f"<li>{esc(g)}</li>" for g in gaps) + "</ul>")
    body += sources.source_list([s["id"] for s in sources_list])
    sections = re.findall(r'<section id="([a-z]+)"><h2>(?:<svg.*?</svg>)?([^<]+)</h2>', body)
    links = "".join(
        ("<hr>" if key == "annual" else "") + f'<a href="#{key}">{"研究重点" if key == "focus" else title}</a>'
        for key, title in sections
    )
    body = '<div class="sheet"><nav aria-label="报告目录">' + links + '</nav><div>' + callout + body + '</div></div>'
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{esc(company)} · 公司研究</title><style>{STYLE}{charts.STYLE}</style></head><body><main>{head}{body}</main></body></html>"
    )
