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
