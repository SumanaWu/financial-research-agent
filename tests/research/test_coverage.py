"""Metric coverage: derived liabilities, bank revenue, earnings-release evidence."""

from datetime import UTC, datetime

from src.company_research.core import TAGS, quarterly_series, select_facts
from src.company_research.evidence import split_sections

FILING = {"accessionNumber": "k", "form": "10-K", "acceptanceDateTime": "2025-02-20T16:00:00.000Z", "reportDate": "2024-12-31"}


def facts(**tags):
    return {"facts": {"us-gaap": {tag: {"units": {"USD": rows}} for tag, rows in tags.items()}}}


def instant(value, end="2024-12-31", accn="k"):
    return {"accn": accn, "end": end, "val": value}


def test_untagged_total_liabilities_come_from_liabilities_and_equity() -> None:
    data = facts(Assets=[instant(100)], StockholdersEquity=[instant(25)], LiabilitiesAndStockholdersEquity=[instant(100)])
    found = select_facts(data, [FILING], datetime(2025, 6, 30, tzinfo=UTC))
    liabilities = [o for o in found if o["metric"] == "liabilities"]
    assert [o["value"] for o in liabilities] == [75]
    assert liabilities[0]["source_id"] == "k:LiabilitiesAndStockholdersEquity:2024-12-31"
    assert "derived" in liabilities[0]
    assert not [o for o in found if o["metric"] == "_lse"]


def test_a_tagged_total_is_kept() -> None:
    data = facts(Liabilities=[instant(70)], StockholdersEquity=[instant(25)], LiabilitiesAndStockholdersEquity=[instant(100)])
    found = select_facts(data, [FILING], datetime(2025, 6, 30, tzinfo=UTC))
    assert [o["value"] for o in found if o["metric"] == "liabilities"] == [70]


def test_quarterly_series_never_leaks_the_helper_metric() -> None:
    data = facts(StockholdersEquity=[instant(25)], LiabilitiesAndStockholdersEquity=[instant(100)])
    series = quarterly_series(data, [FILING], datetime(2025, 6, 30, tzinfo=UTC))
    assert all("_lse" not in q["values"] for q in series["quarters"])


def test_banks_and_capex_have_fallback_tags() -> None:
    assert "RevenuesNetOfInterestExpense" in TAGS["revenue"]
    assert TAGS["capex"][1] == "PaymentsToAcquireProductiveAssets"


def test_an_earnings_release_keeps_prose_and_drops_table_rows() -> None:
    blocks = [
        "Apple reports second quarter results",
        "Revenue grew 5 percent year over year, led by Services, which reached an all-time high.",
        "Total net sales 95,359 90,753 5% 24,780 23,636",
    ]
    sections = split_sections(blocks, "8-K")
    assert [p["text"][:7] for p in sections["press"]] == ["Revenue"]
    assert sections["press"][0]["heading"] == "Apple reports second quarter results"


def test_sec_responses_are_shared_across_researches_and_refetched_when_stale(tmp_path, monkeypatch) -> None:
    from src.company_research import cli

    calls = []
    monkeypatch.setattr(cli, "get_json", lambda url, identity: calls.append(url) or {"url": url})
    cache = cli.sec_cache_dir(tmp_path / "research" / "thread-a")
    assert cache == tmp_path / "research" / ".cache"
    cutoff = datetime(2024, 12, 31, tzinfo=UTC)
    first, hit = cli.cached_json("u", "id", cache, "facts.json", cutoff)
    again, hit_again = cli.cached_json("u", "id", cache, "facts.json", cutoff)
    assert (hit, hit_again, again, len(calls)) == (False, True, first, 1)
    # A cutoff after the cached copy was fetched needs filings the copy may lack.
    cli.cached_json("u", "id", cache, "facts.json", datetime(2999, 1, 1, tzinfo=UTC))
    assert len(calls) == 2


def test_a_foreign_filer_is_researched_from_its_annual_reports() -> None:
    from src.company_research.core import FOREIGN_GAP, filer_kind, fold_delivery

    foreign = {"filings": {"recent": {"form": ["6-K", "20-F", "6-K"]}}}
    assert filer_kind(foreign) == "foreign"
    assert filer_kind({"filings": {"recent": {"form": ["10-K", "20-F"]}}}) == "domestic"
    checks = {"state": "partial", "errors": [], "gaps": ["Only 0 fiscal quarters available before the cutoff"]}
    out = fold_delivery(checks, analysis={}, quarters={"quarters": []}, snapshot={"filer": "foreign"})
    # Delivered, annual only: no quarter gaps, one note saying why.
    assert out["state"] == "partial" and out["gaps"] == [FOREIGN_GAP]


def test_bank_capex_gaps_fold_into_the_financial_note() -> None:
    from src.company_research.core import FINANCIAL_GAP, fold_delivery

    checks = {"state": "partial", "errors": [], "gaps": ["2024-12-31:capex", "2024-12-31:equity"]}
    quarters = {"quarters": [{"start": "2024-01-01"}] * 8, "gaps": ["2024-03-31:capex", "2024-06-30:capex"]}
    out = fold_delivery(checks, analysis={}, quarters=quarters, snapshot={"sic": "6021"})
    assert "2024-12-31:capex" not in out["gaps"] and "2024-12-31:equity" in out["gaps"]
    assert FINANCIAL_GAP in out["gaps"]
    assert not any(g.startswith("Quarterly values unavailable") for g in out["gaps"])


def test_minority_interest_closes_the_balance_sheet() -> None:
    from src.company_research.core import calculate, validate_bundle, ResearchRequest

    def fact(metric, value, tag):
        return {"metric": metric, "value": value, "unit": "USD", "start": None, "end": "2024-12-28", "tag": tag,
                "accession": "0000077476-25-000007", "published_at": "2025-02-03T16:00:00-05:00",
                "source_id": f"0000077476-25-000007:{tag}:2024-12-28"}

    observations = [fact("assets", 1000, "Assets"), fact("liabilities", 800, "Liabilities"),
                    fact("equity", 190, "StockholdersEquity"), fact("noncontrolling_interest", 10, "MinorityInterest")]
    spec = ResearchRequest(cik="77476", as_of="2025-06-30")
    out = validate_bundle(spec, observations, calculate(observations))
    assert not any(e.startswith("balance_sheet_mismatch") for e in out["errors"])


def test_a_utility_s_revenue_and_redeemable_interests_are_read() -> None:
    """Live run: NextEra tags its revenue as a utility and carries redeemable
    noncontrolling interests outside both liabilities and equity."""
    from src.company_research.core import ResearchRequest, calculate, cutoff, select_facts, validate_bundle

    def unit(value, start=None):
        row = {"end": "2024-12-31", "val": value, "accn": "0000753308-25-000011", "fy": 2024, "fp": "FY", "form": "10-K", "filed": "2025-02-14"}
        return {"units": {"USD": [{**row, **({"start": start} if start else {})}]}}

    facts = {"facts": {"us-gaap": {
        "Assets": unit(1000), "Liabilities": unit(700), "StockholdersEquity": unit(250), "MinorityInterest": unit(30),
        "RedeemableNoncontrollingInterestEquityCarryingAmount": unit(20),
        "RegulatedAndUnregulatedOperatingRevenue": unit(400, "2024-01-01"),
        "RevenueFromContractWithCustomerIncludingAssessedTax": unit(380, "2024-01-01"),
        "NetIncomeLoss": unit(40, "2024-01-01"),
    }}}
    filings = [{"accessionNumber": "0000753308-25-000011", "form": "10-K", "acceptanceDateTime": "2025-02-14T16:00:00.000Z", "reportDate": "2024-12-31"}]
    spec = ResearchRequest(cik="753308", as_of="2025-06-30")
    observations = select_facts(facts, filings, cutoff(spec))
    rows = calculate(observations)
    assert rows[-1]["revenue"] == 400 and rows[-1]["mezzanine_equity"] == 20
    assert not any(e.startswith("balance_sheet_mismatch") for e in validate_bundle(spec, observations, rows)["errors"])


def _balance(**values):
    """validate_bundle and the observations of one 10-K's balance sheet."""
    from src.company_research.core import ResearchRequest, calculate, cutoff, select_facts, validate_bundle

    def unit(value):
        return {"units": {"USD": [{"end": "2024-12-31", "val": value, "accn": "0000000001-25-000001", "fy": 2024, "fp": "FY", "form": "10-K", "filed": "2025-02-14"}]}}

    facts = {"facts": {"us-gaap": {tag: unit(value) for tag, value in values.items()}}}
    filings = [{"accessionNumber": "0000000001-25-000001", "form": "10-K", "acceptanceDateTime": "2025-02-14T16:00:00.000Z", "reportDate": "2024-12-31"}]
    spec = ResearchRequest(cik="1", as_of="2025-06-30")
    observations = select_facts(facts, filings, cutoff(spec))
    out = validate_bundle(spec, observations, calculate(observations))
    return out, {o["metric"]: o for o in observations}, [e for e in out["errors"] if e.startswith("balance")]


def test_figures_rounded_one_by_one_need_not_add_up_to_the_last_unit() -> None:
    m = 1e6
    assert not _balance(Assets=137_175 * m, Liabilities=109_783 * m, StockholdersEquity=27_307 * m, MinorityInterest=86 * m, LiabilitiesAndStockholdersEquity=137_175 * m)[2]
    # Four units off is no rounding, and without the company's own total nothing explains it.
    assert _balance(Assets=137_175 * m, Liabilities=109_783 * m, StockholdersEquity=27_307 * m, MinorityInterest=81 * m)[2]


def test_an_item_between_liabilities_and_equity_without_a_tag_is_a_gap_not_a_failure() -> None:
    m = 1e6
    out, found, errors = _balance(Assets=18_400 * m, Liabilities=10_300 * m, StockholdersEquity=8_085.7 * m, LiabilitiesAndStockholdersEquity=18_400 * m)
    assert not errors and round(found["mezzanine_equity"]["value"] / m, 1) == 14.3 and found["mezzanine_equity"]["derived"]
    assert "Balance sheet item without a standard tag:2024-12-31" in out["gaps"]
    # The minority share is total equity less the parent's when only the total is tagged.
    _, found, errors = _balance(Assets=1_000 * m, Liabilities=700 * m, StockholdersEquity=180 * m, LiabilitiesAndStockholdersEquity=1_000 * m,
                                StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest=300 * m)
    assert not errors and found["noncontrolling_interest"]["value"] == 120 * m and "mezzanine_equity" not in found


def test_a_bank_under_ifrs_has_its_total_income_as_revenue() -> None:
    from src.company_research.core import ResearchRequest, cutoff, select_facts

    def year(value):
        return {"units": {"USD": [{"start": "2024-01-01", "end": "2024-12-31", "val": value, "accn": "0000000001-25-000001", "fy": 2024, "fp": "FY", "form": "20-F", "filed": "2025-02-14"}]}}

    filings = [{"accessionNumber": "0000000001-25-000001", "form": "20-F", "acceptanceDateTime": "2025-02-14T16:00:00.000Z", "reportDate": "2024-12-31"}]
    limit = cutoff(ResearchRequest(cik="1", as_of="2025-06-30"))

    def revenue(**tags):
        rows = select_facts({"facts": {"ifrs-full": {t: year(v) for t, v in tags.items()}}}, filings, limit)
        return [r["value"] for r in rows if r["metric"] == "revenue"]

    assert revenue(RevenueAndOperatingIncome=49e9, ProfitLoss=7e9) == [49e9]
    # Revenue itself comes first: the other line may count other income.
    assert revenue(RevenueAndOperatingIncome=49e9, Revenue=45e9) == [45e9]


def test_a_redemption_value_told_in_a_note_is_no_line_of_the_balance_sheet() -> None:
    m = 1e6
    sheet = {"Assets": 2_920.7 * m, "Liabilities": 1_290.9 * m, "MinorityInterest": 2.1 * m, "LiabilitiesAndStockholdersEquity": 2_920.7 * m,
             "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": 1_629.8 * m}
    _, found, errors = _balance(**sheet, RedeemableNoncontrollingInterestEquityRedemptionValue=2.6 * m)
    assert not errors and "mezzanine_equity" not in found and found["noncontrolling_interest"]["value"] == 2.1 * m
    # One the sheet needs stays, and one that fits neither way still stops the report.
    _, found, errors = _balance(**{**sheet, "Liabilities": 1_288.3 * m}, RedeemableNoncontrollingInterestEquityRedemptionValue=2.6 * m)
    assert not errors and found["mezzanine_equity"]["value"] == 2.6 * m
    assert _balance(**sheet, RedeemableNoncontrollingInterestEquityRedemptionValue=900 * m)[1].get("mezzanine_equity") is None


def test_a_large_or_negative_remainder_still_stops_the_report() -> None:
    m = 1e6
    assert _balance(Assets=1_000 * m, Liabilities=500 * m, StockholdersEquity=300 * m, LiabilitiesAndStockholdersEquity=1_000 * m)[2]
    assert _balance(Assets=1_000 * m, Liabilities=720 * m, StockholdersEquity=300 * m, LiabilitiesAndStockholdersEquity=1_000 * m)[2]
    assert _balance(Assets=1_000 * m, Liabilities=700 * m, StockholdersEquity=280 * m, LiabilitiesAndStockholdersEquity=990 * m)[2]
