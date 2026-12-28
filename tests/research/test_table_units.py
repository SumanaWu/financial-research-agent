"""A table's numbers are read in the unit its caption states (once in a real run
Apple's press-release tables were read a thousand times too small, and four
correct sentences were removed)."""

from __future__ import annotations

import pytest

from src.company_research.check import row_scales, share_scale, table_scale, table_values


@pytest.mark.parametrize(("caption", "amounts", "shares"), [
    ("(In millions, except number of shares, which are reflected in thousands, and per-share amounts)", 1e6, 1e3),
    ("(in thousands, except share and per share data)", 1e3, 1.0),
    ("(in millions, except per share amounts)", 1e6, 1e6),
    ("(shares in thousands, dollars in millions)", 1e6, 1e3),
    ("(dollars in billions)", 1e9, 1e9),
    ("(number of shares in thousands)", 1e3, 1e3),
    ("Three Months Ended", 1e6, 1e6),
])
def test_the_caption_s_own_units(caption, amounts, shares) -> None:
    scale = table_scale(caption)
    assert (scale, share_scale(caption, scale)) == (amounts, shares)


def test_per_share_rows_are_not_scaled_and_share_counts_have_their_unit() -> None:
    text = ("Net income | 14,736 | 24,982\nEarnings per share:\nBasic | 0.97\nDiluted | 1.64\n"
            "Shares used in computing earnings per share:\nBasic | 15,171,990\nCash dividends declared per share | 0.25\nTotal assets | 364,980")
    assert table_values(text, 1e6, 1e3) [:7] == [14736e6, 24982e6, 0.97, 1.64, 15171990e3, 0.25, 364980e6]


def test_a_dollar_row_that_mentions_shares_keeps_the_table_s_unit() -> None:
    rows = [["Common stock, 50,400,000 shares authorized", "83,276"], ["Repurchases of common stock", "(94,949)"], ["Diluted", "5"]]
    assert row_scales(rows, 1e6, 1e3) == [1e6, 1e6, 1e6]


def test_points_words_and_declines_in_a_filing_s_paragraph() -> None:
    from src.company_research.check import paragraph_numbers

    ratio = paragraph_numbers("Our operating ratio of 60.3% improved 3.1 points; margins fell 40 basis points.")
    assert [round(v, 6) for v in ratio] == [0.603, 0.031, 0.004, -0.004]
    assert paragraph_numbers("a hypothetical one percentage point decrease in interest rates") == [0.01, -0.01]
    assert paragraph_numbers("net sales decreased 8% and $1.2 billion") == [0.08, -0.08, 1.2e9, -1.2e9]


class _Refs:
    reported_flows: dict = {}
    facts: dict = {}

    def __init__(self, values):
        self.cited_values = lambda known: list(values)


@pytest.mark.parametrize(("text", "values", "held"), [
    ("自由现金流从 15.39 亿美元增至 28.08 亿美元，增加 12.69 亿美元", [15.39e8, 28.08e8], [True, True, True]),
    ("自由现金流从 15.39 亿美元增至 28.08 亿美元，增加 13.69 亿美元", [15.39e8, 28.08e8], [True, True, False]),
    ("现金转换率为 133.78%、131.35% 和 138.52%，都高于 130%", [1.3378, 1.3135, 1.3852], [True, True, True, True]),
    ("现金转换率为 133.78%、129.35% 和 138.52%，都高于 130%", [1.3378, 1.2935, 1.3852], [True, True, True, False]),
    ("现金转换率高于 130%", [9.0], [False]),
    ("净利率 23.97%，另有 1.64% 未说明", [0.2397], [True, False]),
    ("浓缩液占 59%、成品占 41%", [0.59], [True, True]),
    ("美国 211.46 亿美元、美国以外 291.71 亿美元，美国占 42%", [211.46e8, 291.71e8], [True, True, True]),
    ("甲 147.69 亿美元、乙 100.51 亿美元，两者合计占全年 289.43 亿美元的 86%", [147.69e8, 100.51e8, 289.43e8], [True] * 4),
])
def test_a_figure_that_follows_from_the_sentence_s_own_figures(monkeypatch, text, values, held) -> None:
    from src.company_research import check

    monkeypatch.setattr(check, "quarter_totals", lambda *a, **k: [])
    assert [ok for _, ok, _ in check.match_text(_Refs(values), [], text)] == held


def test_a_price_in_a_per_share_column_is_a_price() -> None:
    text = "Three months ended March 31, 2025 | Total shares repurchased | Average price paid per share\nFirst quarter | 29,953,018 | $252.50 | 7,563"
    assert 252.5 in table_values(text, 1e6, 1e6)
    assert 252.5 not in table_values(text.replace("Average price paid per share", "Cost"), 1e6, 1e6)


def test_an_outflow_in_parentheses_is_its_amount_and_a_result_keeps_its_sign():
    from company_research.check import table_values

    text = ("Years Ended | 2024 | 2023\nCapital expenditures of FPL | (7,992) | (9,302)\nRetirements of long-term debt | (10,113) | (7,978)\n"
            "Net cash used in investing activities | (22,264) | (23,467)\nNet income (loss) | (5,698) | 12")
    values = table_values(text, 1e6, 1e6)
    assert {7992e6, -7992e6, 10113e6, 22264e6} <= set(values)
    assert -5698e6 in values and 5698e6 not in values


def test_a_rate_in_a_rows_name_is_one_of_its_numbers():
    from company_research.check import table_values

    values = table_values("Millions | 2024\nNotes and debentures, 2.2% to 7.1% due through February 14, 2072 | 32,044", 1e6, 1e6)
    assert {0.071, 0.022} <= {round(v, 6) for v in values} and 32044e6 in values


def test_a_table_that_changes_its_unit_on_the_way() -> None:
    rows = [
        ["In millions", "3Q26", "2Q26"], ["Earnings", "128", "135"],
        ["In billions"], ["Client assets", "499", "503"], ["Net charge-offs In millions", "(1)", "1"], ["Average loans", "14.8", "14.6"],
    ]
    assert row_scales(rows, 1e6, 1e6)[1:2] + row_scales(rows, 1e6, 1e6)[3:] == [1e6, 1e9, 1e6, 1e9]


def test_a_heading_s_unit_ends_with_its_block_and_a_share_count_s_stays_with_shares() -> None:
    rows = [
        ["Client assets (in billions)"], ["Total", "499"], ["Balance sheet"], ["Total assets", "627,816"],
        ["Weighted average common shares outstanding (in thousands):"], ["Basic", "465,323"], ["Net income", "766"],
    ]
    scales = row_scales(rows, 1e6, 1.0)
    assert [scales[i] for i in (1, 3, 5, 6)] == [1e9, 1e6, 1e3, 1e6]
    title = [["Outlook ($ in millions, except share and per share data)"], ["AFFO", "5,148"], ["Divided by weighted average shares outstanding", "466,200,000"]]
    assert row_scales(title, 1e6, 1.0)[1:] == [1e6, 1.0]


def test_a_heading_right_under_a_unit_reads_in_it() -> None:
    rows = [
        ["Net charge-offs", "1", "2"], ["Client assets (in billions)"], ["Discretionary"], ["Private bank", "138", "129"], ["Total", "472", "421"],
        ["Balance sheet"], ["Total assets", "14,548", "14,644"],
    ]
    scales = row_scales(rows, 1e6, 1e6)
    assert [scales[i] for i in (0, 3, 4, 6)] == [1e6, 1e9, 1e9, 1e6]


def test_a_rate_without_its_sign_in_a_table_of_millions() -> None:
    text = "In millions, except as noted | 3Q26 | 3Q25\nCommon equity tier 1 (CET1) capital ratio | 9.8 | 10.7\nTotal revenue | 6,562 | 5,915\nInterest rate contracts | 1,204 | 990"
    values = table_values(text, 1e6, 1e6)
    assert {0.098, 0.107} <= {round(v, 6) for v in values}
    # An amount is never read as a rate.
    assert not {65.62, 12.04, 9.9} & {round(v, 6) for v in values}


def test_a_loss_named_after_its_size_is_the_filed_minus(monkeypatch) -> None:
    from src.company_research import check

    monkeypatch.setattr(check, "quarter_totals", lambda *a, **k: [])
    held = [ok for _, ok, _ in check.match_text(_Refs([-4.16e8]), [], "部分抵消了 4.16 亿美元营业亏损")]
    wrong = [ok for _, ok, _ in check.match_text(_Refs([-4.16e8]), [], "实现 4.16 亿美元营业利润，亏损收窄")]
    assert (held, wrong) == ([True], [False])


def test_a_percent_sign_on_the_first_row_only() -> None:
    from src.company_research.check import unsigned_rates

    rows = [["Comparable sales change", "(3.8)%", "(3.7)%"], ["Drivers of change"], ["Number of transactions (traffic)", "(2.4)", "(1.9)"],
            ["Sales", "$ 23.8", "$ 24.5"], ["Stores", "19.1", "20.0"]]
    assert unsigned_rates(rows)[2] == [[], [-0.024], [-0.019]]
    # After an amount the column is one of amounts again.
    assert unsigned_rates(rows)[4] == [[], [], []]
    # A column of changes beside one of amounts: only the changes are rates.
    assert unsigned_rates([["Europe", "1,204", "9%"], ["Asia", "118", "4"]])[1] == [[], [], [0.04]]


def test_a_fall_named_after_its_size() -> None:
    from src.company_research.check import text_numbers

    assert [round(n["value"], 4) for n in text_numbers("数字渠道 4.7% 的增长抵不过门店渠道 5.7% 的下滑")] == [0.047, -0.057]


def test_a_wrong_citation_is_told_where_the_figure_stands(tmp_path) -> None:
    import json

    from src.company_research.check import References, _check_text

    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "a.json").write_text(json.dumps({"accession": "0001-25-1", "form": "10-K", "report_date": "2024-12-31", "sections": {"mdna": [
        {"id": "0001-25-1#mdna-p15", "text": "Our revenue was $12.3 billion."},
        {"id": "0001-25-1#mdna-p20", "text": "We expect capital expenditures between $38 billion and $42 billion."}]}}))
    refs = References(tmp_path)
    issues = _check_text(refs, 0, "资本开支指引为 380 亿至 420 亿美元", ["0001-25-1#mdna-p15"])
    assert len(issues) == 2 and all("0001-25-1#mdna-p20" in i["fix"] for i in issues)


def test_a_dash_and_a_rate_in_a_row_s_name_are_cells_too(tmp_path) -> None:
    import json

    from src.company_research.check import References, _check_text

    rows = [["USD millions", "2024", "Change"], ["iPhone", "201,183", "—%"], ["Loans, weighted average interest rate 20.8% (2023: 13.2%)", "785", "12"]]
    text = "\n".join(" | ".join(r) for r in rows)
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "a.json").write_text(json.dumps({"report_date": "2024-12-31", "sections": {"table": [{"id": "a#table-p1", "text": text, "rows": rows}]}}))
    refs = References(tmp_path)
    assert not _check_text(refs, 0, "iPhone 收入 2,011.83 亿美元，与上年持平", ["a#table-p1:r2c2", "a#table-p1:r2c3"])
    assert not _check_text(refs, 0, "平均利率由 13.2% 升至 20.8%", ["a#table-p1:r3c1"])
    # A row that is not there is still no source, and its table is named.
    assert "a#table-p1" in _check_text(refs, 0, "收入 2,011.83 亿美元", ["a#table-p1:r9c2"])[0]["fix"]


def test_what_is_left_and_a_flow_named_further_on(monkeypatch) -> None:
    from src.company_research import check

    monkeypatch.setattr(check, "quarter_totals", lambda *a, **k: [])
    assert all(ok for _, ok, _ in check.match_text(_Refs([11e8, 8.64e8]), [], "总额度 11 亿美元，已募资 8.64 亿美元，年末仅剩约 2.36 亿美元"))
    assert all(ok for _, ok, _ in check.match_text(_Refs([-3.47e8]), [], "按当年 3.47 亿美元的经营现金流出速度"))


def _table(tmp_path, rows, heading="(In millions, except per share data)"):
    import json

    from src.company_research.check import References

    (tmp_path / "evidence").mkdir()
    paragraph = {"id": "a#table-p1", "heading": heading, "text": "\n".join(" | ".join(r) for r in rows), "rows": rows}
    (tmp_path / "evidence" / "a.json").write_text(json.dumps({"report_date": "2026-05-31", "sections": {"table": [paragraph]}}))
    return References(tmp_path)


def _wrong(refs, text, *cells):
    from src.company_research.check import match_text

    return [n["text"] for n, ok, _ in match_text(refs, [f"a#table-p1{c}" for c in cells], text) if not ok]


def test_a_percent_change_column_prints_its_figures_bare(tmp_path) -> None:
    refs = _table(tmp_path, [["2026", "2025", "Percent Change"], ["Ground segment", "5,912", "4,885", "21"],
                             ["Freight segment", "616", "1,489", "(59)"], ["Ground margin", "7.2%", "6.5%", "70", "bp"]])
    assert _wrong(refs, "地面业务增长 21%，货运下降 59%", ":r2c4", ":r3c4") == []
    assert _wrong(refs, "地面业务增长 24%，货运增长 59%", ":r2c4", ":r3c4") == ["24%", "59%"]
    # Seventy basis points are no 70%, and an amount beside the column is no rate.
    assert _wrong(refs, "利润率提高 70%", ":r4c4") == ["70%"]


def test_a_corner_that_names_the_unit_keeps_the_columns_in_place(tmp_path) -> None:
    refs = _table(tmp_path, [["In millions, except per share amounts", "2026", "2025", "PercentChange"], ["Total Revenue", "22,855", "20,432", "12"],
                             ["Restructuring", "44", "45", "(2)"], ["Shares held", "239", "237"]])
    assert _wrong(refs, "收入增长 12%", ":r2c4") == []
    assert _wrong(refs, "重组支出为收入的 45%", ":r3c3") == ["45%"]


def test_prices_per_share_and_per_ton_are_written_in_full(tmp_path) -> None:
    refs = _table(tmp_path, [["Diluted EPS", "Diluted EPS"], ["Net earnings", "1,744", "7.52", "2,027", "8.46"], ["Average Sales Price per Ton", "1,493", "1,367"]])
    assert _wrong(refs, "每股收益由 8.46 美元降至 7.52 美元，均价 1,493 美元", ":r2c5", ":r2c3", ":r3c2") == []
    assert _wrong(refs, "每股收益 7.62 美元", ":r2c3") == ["7.62 美元"]


def test_two_thousand_with_a_comma_is_no_year(tmp_path) -> None:
    refs = _table(tmp_path, [["2026", "2025"], ["Purchases of common stock", "(2,000)", "(776)"]])
    assert _wrong(refs, "回购 20.00 亿", "") == []


def test_a_cost_the_table_writes_as_a_minus_is_told_by_its_size(tmp_path) -> None:
    from src.company_research.check import _check_text

    refs = _table(tmp_path, [["2026", "2025"], ["Spin-off costs", "(738)", "(38)"], ["Restructuring costs", "(12)", "45"], ["Segment result", "(300)", "20"]])
    assert _wrong(refs, "分拆成本 7.38 亿", ":r2c2") == []
    # A cost that is a minus in one year only is a reversal, and a result's sign is the finding.
    assert _wrong(refs, "重组费用 0.12 亿", ":r3c2") == ["0.12 亿"]
    assert "正负号" in _check_text(refs, 0, "分部利润 3.00 亿", ["a#table-p1:r4c2"])[0]["problem"]


def test_a_measure_under_either_prefix_is_the_same_one() -> None:
    from src.company_research.check import fact_aliases

    observations = [{"metric": m, "start": "2025-01-01", "end": "2025-12-31", "value": v, "source_id": f"a:{m}:2025-12-31"}
                    for m, v in (("operating_cashflow", 9e9), ("capex", 4e9))]
    aliases = fact_aliases(observations, [{"period": "2025-12-31", "free_cashflow": 5e9}], [])
    assert aliases["fact:free_cashflow:FY2025"] == aliases["calc:free_cashflow:FY2025"]


def test_a_row_cited_as_a_whole_stands_for_its_figures(tmp_path) -> None:
    from src.company_research.check import check_and_repair

    refs = _table(tmp_path, [["2026", "2025"], ["Cash flows:"], ["Accounts receivable", "(308)", "(153)"], ["Interest paid", "151", "167"]])
    read = lambda text, *rows: check_and_repair(refs, "risks", [{"text": text, "sources": [f"a#table-p1:{r}" for r in rows]}])  # noqa: E731
    issues, _, (claim,) = read("应收账款占用 3.08 亿（上年 1.53 亿），付息 1.51 亿", "r3", "r4")
    assert not issues and claim["sources"] == [f"a#table-p1:{c}" for c in ("r3c2", "r3c3", "r4c2", "r4c3")]
    assert read("付息 1.61 亿", "r4")[0]
    # A row without figures, or one the table does not have, is still no source.
    assert read("付息 1.51 亿", "r2")[0] and read("付息 1.51 亿", "r9")[0]


def test_an_average_price_column_in_a_table_of_thousands_is_written_in_full(tmp_path) -> None:
    refs = _table(tmp_path, [["Homes", "Dollar Value (In thousands)", "Average Sales Price"], ["2025", "2025", "2025"], ["Total", "82,583", "32,307,991", "391,000"]], "Deliveries:")
    assert _wrong(refs, "均价 391,000 美元，金额 323.08 亿美元", ":r3c4", ":r3c3") == []
    assert _wrong(refs, "均价 381,000 美元", ":r3c4") == ["381,000 美元"]


def test_a_range_s_dash_is_no_minus() -> None:
    from src.company_research.check import text_numbers

    assert [round(n["value"], 4) for n in text_numbers("毛利率 15%-16%，收入 120.65亿-121.05亿，增速为-3%")] == [0.15, 0.16, 120.65e8, 121.05e8, -0.03]


def test_a_year_s_multiples_are_no_multiple_of_the_year() -> None:
    from src.company_research.check import text_numbers

    assert [n["text"] for n in text_numbers("FY2024倍数：市盈率从33.04倍降至28.97倍")] == ["33.04倍", "28.97倍"]


def test_a_plain_dollar_amount_in_a_paragraph_is_a_figure() -> None:
    from src.company_research.check import paragraph_numbers

    assert paragraph_numbers("The average policy is approximately $19,000 in annual premiums, for 12 agents.") == [19000.0]
    assert -6.91e8 in paragraph_numbers("offset by (4) a decrease in accounts payable and other liabilities of $691 million")


def test_a_table_that_leaves_its_unit_out_has_the_one_known_figures_are_printed_in() -> None:
    from src.company_research.check import printed_scale

    known = [34_186_796_000.0, 2_078_000_000.0]
    assert printed_scale([[["Revenue", "$34,186,796"], ["Repurchases", "(992,697)"]]], known) == 1e3
    assert printed_scale([[["Net income", "2,078"], ["Shares (in thousands)", "98,288"]]], known) == 1e6
    assert printed_scale([[["Deliveries", "82,583"]]], known) == 1e6  # nothing known in it: millions, as before


def test_a_range_s_unit_is_told_once_after_both_figures() -> None:
    from src.company_research.check import paragraph_numbers

    assert paragraph_numbers("revenues between $10.325 and $10.365 billion, up 14 - 15%") == pytest.approx([10.325e9, 10.365e9, 0.14, 0.15])


def test_unit_costs_under_a_per_pound_heading_are_written_in_full(tmp_path) -> None:
    refs = _table(tmp_path, [["Net cash costs", "2,925"], ["Gross profit per pound of copper:"], ["Unit net cash costs", "3.01"], ["Reconciliation"], ["Total costs", "3,562"]], "(In millions)")
    assert _wrong(refs, "单位成本 3.01 美元，总成本 35.62 亿美元", ":r3c2", ":r5c2") == []
    assert _wrong(refs, "单位成本 3.11 美元", ":r3c2") == ["3.11 美元"]


def test_a_cost_named_by_every_column_is_written_as_a_size(tmp_path) -> None:
    refs = _table(tmp_path, [["2025", "2024"], ["Interest Expense, Net", "Interest Expense, Net"], ["Total for the line item", "(264)", "(201)"], ["Hedged items", "(48)", "34"]], "(In millions)")
    assert _wrong(refs, "净利息支出由 2.01 亿美元增至 2.64 亿美元", "") == []
    assert _wrong(refs, "对冲项目带来 0.48 亿美元", "") == ["0.48 亿美元"]


def test_money_put_into_receivables_is_a_minus_of_the_cash_flow_statement(tmp_path) -> None:
    rows = [["Cash Flows from Operating Activities"], ["Receivables", "(7,000)", "(2,155)"], ["Inventories", "310", "(2,507)"], ["Other current and non-current assets", "(11,731)", "(5,684)"]]
    refs = _table(tmp_path, rows, "(In millions)")
    assert _wrong(refs, "应收账款增加 70.00 亿美元，其他流动及非流动资产增 117.31 亿美元", "") == []
    assert _wrong(refs, "存货增加 3.10 亿美元，应收账款带来 70.00 亿美元", "") == ["70.00 亿美元"]
    (tmp_path / "other").mkdir()
    refs = _table(tmp_path / "other", rows[1:], "(In millions)")
    assert _wrong(refs, "应收账款增加 70.00 亿美元", "") == ["70.00 亿美元"]  # a change column, not a cash flow


def test_a_rate_in_brackets_is_a_minus_in_prose_too() -> None:
    from src.company_research.check import paragraph_numbers

    read = paragraph_numbers("midpoint growth rates of (3.0)%, 11.0% and 16.2%; margin rose (12%)")
    assert -0.03 in read and 0.11 in read and -0.11 not in read and -0.12 not in read


def test_a_slide_s_unit_is_told_once() -> None:
    from src.company_research.check import paragraph_numbers

    read = paragraph_numbers("Reconciliation ($M) 2024 2025 Net interest income $ 5,578 Lease expense (1,708) Total 7,474")
    assert {5_578e6, -1_708e6, 7_474e6} <= set(read) and 2024e6 not in read
    assert 5_578e6 not in paragraph_numbers("Net interest income $ 5,578")


def test_figures_of_a_total_row_without_a_name_are_put_right(tmp_path) -> None:
    from src.company_research.check import check_and_repair

    refs = _table(tmp_path, [["(in millions)", "Media", "Studios"], ["External", "22,168", "8,080"], ["27,090", "11,286"]])
    read = lambda text, cell: check_and_repair(refs, "business", [{"text": text, "sources": [f"a#table-p1:{cell}"]}])  # noqa: E731
    issues, _, (claim,) = read("媒体收入 270.90 亿美元", "r3c2")
    assert not issues and claim["sources"] == ["a#table-p1:r3c1"]
    # A named row's cell is not moved, nor one whose claim would still not pass.
    assert read("媒体收入 221.68 亿美元", "r2c3")[0] and read("媒体收入 280.90 亿美元", "r3c2")[0]


def test_a_gain_taken_back_out_of_cash_flow_is_told_by_its_size(tmp_path) -> None:
    refs = _table(tmp_path, [["Gain on short-term investment", "(3,254)", "—"], ["Gain (loss) on hedges", "(20)", "5"]])
    assert _wrong(refs, "投资收益 32.54 亿", ":r1c2") == []
    assert _wrong(refs, "对冲收益 0.20 亿", ":r2c2") == ["0.20 亿"]


def test_a_sum_s_short_id_may_leave_its_ending_out() -> None:
    from src.company_research.check import fact_aliases

    quarters = [{"label": f"FY2026 Q{n}", "start": "2026-01-01", "end": "2026-03-31", "values": {"revenue": {"value": n * 1e9, "sources": [f"a:r:{n}"]}}} for n in (1, 2)]
    aliases = fact_aliases([], [], quarters)
    assert aliases["calc:revenue:FY2026Q1-Q2"] == aliases["calc:revenue:FY2026Q1-Q2:sum"]


def test_a_sign_kept_in_the_cell_is_part_of_the_figure() -> None:
    from src.company_research.check import table_numbers

    assert table_numbers("$3,448 | (6.1%) | (6.1)% | $(95) | ($95) | −12 | 4.9x | 2026 | $2,026 | 6.1%", 1.0) == [
        3448.0, -0.061, -0.061, -95.0, -95.0, -12.0, 4.9, 2026.0, 0.061]


def test_a_row_of_net_income_and_eps_holds_amounts_and_prices(tmp_path) -> None:
    refs = _table(tmp_path, [["EPS", "EPS"], ["Adjusted Net income and Adjusted EPS", "$10,398", "$2.90", "$12,909", "$3.46"], ["Basic and diluted earnings per share", "2.90", "3.46"]])
    assert _wrong(refs, "调整后净利润 103.98 亿美元、每股 2.90 美元", ":r2c2", ":r2c3") == []
    assert _wrong(refs, "每股收益 2.90 美元", ":r3c2") == []
    assert _wrong(refs, "调整后净利润 103.98 亿美元、每股 2.80 美元", ":r2c2", ":r2c3") == ["2.80 美元"]


def test_a_sentence_that_goes_against_its_own_figures_is_stopped() -> None:
    from src.company_research.check import wrong_way

    assert wrong_way("收入从 100.12 亿美元降至 106.45 亿美元") and wrong_way("利润率由 FY2024 的 5.9%（调整后）升至约 5.7%")
    for right in ("收入从 100.12 亿美元增至 106.45 亿美元", "亏损由 5.00 亿收窄至 3.00 亿", "从 -3.00 亿升至 2.00 亿",
                  "收入 100 亿，毛利率降至 40%，成本 120 亿", "收入为 90 亿，降至行业均值 100 亿以下"):
        assert not wrong_way(right), right


def test_signs_and_units_written_wrong_are_not_let_through(tmp_path) -> None:
    refs = _table(tmp_path, [["2026", "2025"], ["Net income", "2,255", "1,483"], ["Accounts receivable", "(308)", "(153)"], ["Operating income", "546", "(120)"]])
    assert _wrong(refs, "净利润 22.55 亿，较 14.83 亿增长 52%", ":r2c2", ":r2c3") == []
    assert _wrong(refs, "净利润 22.55 亿，较 14.83 亿下降 52%", ":r2c2", ":r2c3") == ["52%"]
    assert _wrong(refs, "净利润 22.55百万，上年 14.83 亿", ":r2c2", ":r2c3") == ["22.55百万"]
    # "占用" turns the figure beside it, and no other of the sentence.
    assert _wrong(refs, "应收占用 3.08 亿，营业利润 1.20 亿", ":r3c2", ":r4c3") == ["1.20 亿"]
