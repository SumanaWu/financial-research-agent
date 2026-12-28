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
    assert paragraph_numbers("net sales decreased 8% and $1.2 billion") == [0.08, -0.08, 1.2e9]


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
    assert 252.5 not in table_values(text.replace(" per share", ""), 1e6, 1e6)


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
