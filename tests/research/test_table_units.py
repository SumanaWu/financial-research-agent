"""A table's numbers are read in the unit its caption states (Phase 7 acceptance:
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
    assert table_values(text, 1e6, 1e3) == [14736e6, 24982e6, 0.97, 1.64, 15171990e3, 0.25, 364980e6]


def test_a_dollar_row_that_mentions_shares_keeps_the_table_s_unit() -> None:
    rows = [["Common stock, 50,400,000 shares authorized", "83,276"], ["Repurchases of common stock", "(94,949)"], ["Diluted", "5"]]
    assert row_scales(rows, 1e6, 1e3) == [1e6, 1e6, 1e6]
