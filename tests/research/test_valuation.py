"""Point-in-time valuation: unadjusted prices, cover-page shares, multiples."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from src.company_research.core import VALUATION_GAP, fold_delivery, valuation_reference_ids
from src.company_research.valuation import build_valuation, price_on, share_counts, shares_near, split_events, daily_closes

NY = ZoneInfo("America/New_York")


def stamp(day):
    return int(datetime(day.year, day.month, day.day, 16, tzinfo=NY).timestamp())


def chart(points, splits=()):
    return {
        "timestamp": [stamp(d) for d, _ in points],
        "indicators": {"quote": [{"close": [c for _, c in points]}]},
        "events": {"splits": {str(stamp(d)): {"date": stamp(d), "numerator": r, "denominator": 1} for d, r in splits}},
    }


# A 4:1 split on 2024-06-10: Yahoo shows the earlier close divided by four.
CHART = chart(
    [(date(2023, 12, 29), 25.0), (date(2024, 6, 10), 30.0), (date(2024, 12, 31), 40.0)],
    splits=[(date(2024, 6, 10), 4)],
)
METRICS = [{"period": "2023-12-31", "revenue": 1000.0, "net_income": 100.0, "free_cashflow": 50.0}]
OBS = [
    {"metric": "net_income", "end": "2023-12-31", "source_id": "acc-k:NetIncomeLoss:2023-12-31"},
    {"metric": "revenue", "end": "2023-12-31", "source_id": "acc-k:Revenues:2023-12-31"},
]
COUNTS = [
    {"date": "2024-02-01", "shares": 10.0, "accession": "acc-k"},
    {"date": "2024-10-25", "shares": 40.0, "accession": "acc-q"},
]


def test_split_adjusted_closes_are_undone_to_the_traded_price() -> None:
    closes, splits = daily_closes(CHART), split_events(CHART)
    assert price_on(closes, splits, date(2023, 12, 31), chart_end=date(2024, 12, 31)) == (date(2023, 12, 29), 100.0)
    assert price_on(closes, splits, date(2024, 12, 31), chart_end=date(2024, 12, 31)) == (date(2024, 12, 31), 40.0)
    # No trade within a week before the date: no price rather than a stale one.
    assert price_on(closes, splits, date(2023, 6, 1), chart_end=date(2024, 12, 31)) is None


def test_multiples_use_shares_in_the_same_terms_as_the_price() -> None:
    valuation = build_valuation(
        ticker="TEST", chart=CHART, chart_url="https://example.test/chart", metrics=METRICS, observations=OBS,
        counts=COUNTS, as_of=date(2024, 12, 31), cutoff_day=date(2024, 12, 31),
    )
    year, now = valuation["rows"]
    assert (year["price"], year["shares"], year["market_cap"]) == (100.0, 10, 1000)
    assert (year["pe"], year["ps"], year["fcf_yield"]) == (10.0, 1.0, 0.05)
    assert "acc-k:NetIncomeLoss:2023-12-31" in year["sources"] and year["sources"][0] == "price:TEST:2023-12-29"
    assert (now["id"], now["price"], now["shares"], now["market_cap"]) == ("valuation:as_of", 40.0, 40, 1600)
    assert {"valuation:2023-12-31", "price:TEST:2023-12-29", "acc-q"} <= valuation_reference_ids(valuation)


def test_a_cover_count_reported_before_a_split_is_restated() -> None:
    counts = [{"date": "2024-02-01", "shares": 10.0, "accession": "acc-k"}]
    valuation = build_valuation(
        ticker="TEST", chart=CHART, chart_url="u", metrics=METRICS, observations=OBS,
        counts=counts, as_of=date(2024, 12, 31), cutoff_day=date(2024, 12, 31),
    )
    assert valuation["rows"][-1]["shares"] == 40


def test_share_counts_only_from_filings_before_the_cutoff_and_classes_add_up() -> None:
    facts = {"facts": {"dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"accn": "a", "end": "2024-02-01", "val": 6},
        {"accn": "a", "end": "2024-02-01", "val": 4},
        {"accn": "late", "end": "2025-02-01", "val": 99},
    ]}}}}}
    filings = [
        {"accessionNumber": "a", "form": "10-K", "acceptanceDateTime": "2024-02-02T16:00:00.000Z"},
        {"accessionNumber": "late", "form": "10-K", "acceptanceDateTime": "2025-02-02T16:00:00.000Z"},
    ]
    counts = share_counts(facts, filings, datetime(2024, 12, 31, tzinfo=UTC))
    assert counts == [{"date": "2024-02-01", "shares": 10, "accession": "a"}]
    assert shares_near(counts, date(2023, 12, 31))["accession"] == "a"


def test_valuation_rows_replace_the_gap_and_a_reason_explains_it() -> None:
    checks = {"gaps": [VALUATION_GAP], "errors": [], "state": "partial"}
    fold_delivery(checks, valuation={"rows": [{"id": "x"}]})
    assert VALUATION_GAP not in checks["gaps"]
    checks = {"gaps": [VALUATION_GAP], "errors": [], "state": "partial"}
    fold_delivery(checks, valuation={"rows": [], "reason": "market data unavailable"})
    assert "Valuation unavailable: market data unavailable" in checks["gaps"]


def test_a_bank_gets_the_cash_flow_caveat() -> None:
    checks = {"gaps": [], "errors": [], "state": "partial"}
    fold_delivery(checks, snapshot={"sic": "6021"})
    assert checks["gaps"][0].startswith("Financial company:")
