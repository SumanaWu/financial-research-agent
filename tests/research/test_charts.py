"""The report's figures draw what the tables hold, and nothing where they hold nothing."""

import re
from datetime import date

from src.company_research import charts
from src.company_research.report import claim_text, kpis, peer_figures, render_claims, short_name, trend_figures
from src.company_research.valuation import month_ends


def test_a_missing_value_is_a_gap_in_the_line() -> None:
    html = charts.lines("利润率", "", ["2021", "2022", "2023", "2024", "2025"], [("净利率", [10.0, 12.0, None, 11.0, 9.0], 1)], unit="%")
    assert html.count("<polyline") == 2 and html.count('class="pt s1') == 4
    assert re.search(r"<b>2023</b>.*?—", html)


def test_a_figure_needs_two_values() -> None:
    assert charts.columns("营业收入", "", ["2024", "2025"], [None, 5.0]) == ""
    assert charts.lines("净利率", "", ["2024", "2025"], [("净利率", [None, 5.0], 1)]) == ""
    assert charts.ranked("市盈率", "", [("甲", 12.0, True), ("乙", None, False)], show=str) == ""
    assert charts.price_line([["2025-01-31", 10.0]], [], note="") == ""


def test_a_loss_hangs_below_the_zero_line() -> None:
    html = charts.columns("净利润", "", ["2023", "2024", "2025"], [10.0, -10.0, 20.0])
    zero = float(re.search(r'grid zero" style="bottom:([\d.]+)%', html)[1])
    bar = re.search(r'class="col neg" style="[^"]*?bottom:([\d.]+)%;height:([\d.]+)%', html)
    assert zero > 0 and abs(float(bar[1]) + float(bar[2]) - zero) < 0.02


def test_every_section_icon_is_nine_by_nine() -> None:
    assert all(len(rows) == 9 and {len(r) for r in rows} == {9} for rows in (v.split("|") for v in charts.ICONS.values()))


def test_the_figures_follow_the_kind_of_company() -> None:
    rows = [{"period": f"{y}-12-31", "revenue": 1e10, "net_margin": 0.2, "roe": 0.1, "efficiency_ratio": 0.6, "operating_margin": 0.3, "operating_cashflow": 2e9} for y in (2023, 2024, 2025)]
    bank, general = trend_figures(rows, None, "bank"), trend_figures(rows, None, "general")
    assert "效率比" in bank and "现金流" not in bank and "营业利润率" not in bank
    assert "营业利润率" in general and "现金流" in general
    peers = {"companies": [{"name": n, "primary": n == "A", "values": {"roe": 0.1, "operating_margin": 0.2}} for n in "AB"]}
    assert "ROE" in peer_figures(peers, "bank") and "营业利润率" not in peer_figures(peers, "bank")


def test_month_ends_run_through_a_split_and_stop_at_the_cutoff() -> None:
    # Closes adjusted for every split to the chart's end, one of them after the cutoff.
    closes = [(date(2024, 1, 30), 25.0), (date(2024, 1, 31), 26.0), (date(2024, 2, 29), 27.0), (date(2024, 3, 28), 28.0)]
    splits = [(date(2024, 2, 10), 4.0), (date(2024, 3, 15), 2.0)]
    assert month_ends(closes, splits, date(2024, 2, 29)) == [["2024-01-31", 52.0], ["2024-02-29", 54.0]]


class Cites:
    def cite(self, refs):
        return ""


def test_readings_are_set_apart_from_facts() -> None:
    html = render_claims([{"text": "事实一。", "sources": ["a"]}, {"text": "推断。", "sources": ["a"], "view": True}, {"text": "事实二。", "sources": ["a"]}], Cites())
    facts, readings = html.split('<div class="reading">')
    assert "事实一" in facts and "事实二" in facts and "推断" in readings
    assert "分析</span>推断" in render_claims([{"text": "推断。", "sources": ["a"], "view": True}], Cites(), inline=True)


def test_a_topic_phrase_leads_and_a_figure_does_not() -> None:
    assert claim_text("现金流：增长<5%").startswith('<span class="lead">现金流：</span>') and "&lt;5%" in claim_text("现金流：增长<5%")
    assert "lead" not in claim_text("截至2025年底，公司称：增长") and "lead" not in claim_text("2025年收入：100亿")


def test_a_filer_name_keeps_its_initials() -> None:
    assert [short_name(n) for n in ("AMERICAN TOWER CORP /MA/", "SBA COMMUNICATIONS CORP", "Apple Inc.", "AT&T INC.", "3M CO")] == ["American Tower", "SBA Communications", "Apple", "AT&T", "3M"]


def test_a_bank_is_not_introduced_by_its_cash_flow() -> None:
    rows = [{"period": f"{y}-12-31", "revenue": 1e10, "roe": 0.1, "free_cashflow": 3e9} for y in (2024, 2025)]
    assert "ROE" in kpis(rows, None, "bank") and "自由现金流" not in kpis(rows, None, "bank")
    assert "自由现金流" in kpis(rows, None, "general")
