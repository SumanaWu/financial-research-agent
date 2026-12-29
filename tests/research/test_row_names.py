"""A row is named by what its figure holds, so nobody reads more into it."""

from src.company_research.briefs import BASE_METRICS, cash_label

CASH = "0001-25-1:CashAndCashEquivalentsAtCarryingValue:2025-12-31"
TOTAL = "0001-25-1:CashCashEquivalentsAndShortTermInvestments:2025-12-31"


def test_cash_without_short_investments_is_not_called_the_total():
    assert "不含短期投资" in cash_label([CASH])
    assert cash_label([TOTAL]) == "现金及短期投资"
    assert "有的期间" in cash_label([CASH, TOTAL])


def test_shares_bought_are_not_called_a_buyback():
    # Shares withheld for staff taxes and shares a staff trust buys sit on the same line.
    label = dict(BASE_METRICS)["buybacks"]
    assert label.startswith("买入本公司股票") and "代扣税" in label


def test_a_year_closing_in_the_first_days_of_january_is_the_year_before() -> None:
    from src.company_research.core import fiscal_year

    # 52/53-week years closing on the Friday nearest December 31, one of each length.
    assert [fiscal_year(end) for end in ("2023-12-29", "2025-01-03", "2026-01-02")] == [2023, 2024, 2025]
    assert [fiscal_year("", start) for start in ("2022-12-31", "2023-12-30", "2025-01-04", "2026-01-03")] == [2023, 2024, 2025, 2026]
    # Calendar, June, September and retail years keep the year they end in.
    assert [fiscal_year(end) for end in ("2025-12-31", "2024-06-30", "2024-09-28", "2025-02-01")] == [2025, 2024, 2024, 2025]
    assert [fiscal_year("", start) for start in ("2025-01-01", "2023-07-01", "2023-10-01", "2024-02-04")] == [2025, 2024, 2024, 2025]


def test_the_brief_says_an_empty_cell_is_not_a_missing_disclosure(tmp_path) -> None:
    from src.company_research.briefs import common_brief

    assert "不表示公司没有披露" in common_brief(tmp_path, {"cik": "1", "as_of": "2026-12-01"}, "X")[0]
