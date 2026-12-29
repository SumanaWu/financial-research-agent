"""SEC figures for agents' code: what is picked, named and refused."""

from __future__ import annotations

import pytest

from src.server.services import open_data
from src.server.services.open_data import sec, source
from src.server.services.open_data.source import Source, SourceError

INSTANCE = """<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:co="http://co.com/2025">
{contexts}
<unit id="usd"><measure>iso4217:USD</measure></unit>
{facts}
</xbrl>"""


def context(name: str, start: str, end: str, **dims: str) -> str:
    members = "".join(f'<xbrldi:explicitMember dimension="us-gaap:{a}">co:{m}</xbrldi:explicitMember>' for a, m in dims.items())
    return (f'<context id="{name}"><entity><identifier scheme="s">1</identifier>{f"<segment>{members}</segment>" if members else ""}</entity>'
            f"<period><startDate>{start}</startDate><endDate>{end}</endDate></period></context>")


def fact(where: str, value: str, tag: str = "us-gaap:Revenues") -> str:
    return f'<{tag} contextRef="{where}" unitRef="usd" decimals="-6">{value}</{tag}>'


YEAR = ("2025-01-01", "2025-12-31")


def test_segments_keep_the_operating_figure_the_total_and_parts_of_parts() -> None:
    body = INSTANCE.format(
        contexts="".join([
            context("all", *YEAR), context("quarter", "2025-10-01", "2025-12-31"),
            context("a", *YEAR, StatementBusinessSegmentsAxis="BrandSegmentMember"),
            context("a_op", *YEAR, StatementBusinessSegmentsAxis="BrandSegmentMember", ConsolidationItemsAxis="OperatingSegmentsMember"),
            context("b", *YEAR, StatementBusinessSegmentsAxis="OtherSegmentMember"),
            context("a_cn", *YEAR, StatementBusinessSegmentsAxis="BrandSegmentMember", SubsegmentsAxis="GreaterChinaMember"),
            context("a_eu", *YEAR, StatementBusinessSegmentsAxis="BrandSegmentMember", SubsegmentsAxis="EuropeMember"),
            context("legal", *YEAR, LegalEntityAxis="ParentMember"),
        ]),
        facts="".join([
            fact("all", "100"), fact("quarter", "25"), fact("a", "80"), fact("a_op", "85"), fact("b", "20"), fact("a_cn", "30"), fact("a_eu", "50"), fact("legal", "7"),
            fact("a", "3", "co:OnlyOneMemberHasThis"), fact("all", "x"),
        ]),
    )
    rows = sec._segment_rows(body.encode(), "annual", 3, {"BrandSegmentMember": "The Brand"})
    assert [(r["axis"], r["member"], r["metric"], r["value"]) for r in rows] == [
        ("total", "Total company", "revenue", 100),
        ("segment", "Other", "revenue", 20), ("segment", "The Brand", "revenue", 85),
        ("segment / subsegment", "The Brand / Europe", "revenue", 50), ("segment / subsegment", "The Brand / Greater China", "revenue", 30),
    ]


def test_a_member_is_named_as_the_company_names_it() -> None:
    labels = b"""<linkbase xmlns="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink">
      <loc xlink:label="l1" xlink:href="co.xsd#co_ConsumerMember"/><labelArc xlink:from="l1" xlink:to="t1"/>
      <label xlink:label="t1" xlink:role="http://www.xbrl.org/2003/role/label">Consumer &amp; Community Banking [Member]</label></linkbase>"""
    assert sec._member_labels(labels) == {"ConsumerMember": "Consumer & Community Banking"}
    assert sec._member_name("GreaterChinaSegmentMember") == "Greater China"


def test_filing_text_keeps_a_table_row_on_one_line_and_finds_the_passage() -> None:
    page = "<html><body><p>Intro words.</p>" + "<p>Filler text about nothing.</p>" * 200 + (
        "<table><tr><td>Gross margin</td><td>$</td><td>19,911</td><td>(</td><td>2</td><td>)%</td></tr></table>"
        "<p>Greater China revenues fell on lower traffic.</p></body></html>")
    text = sec._plain_text(page.encode())
    assert "Gross margin | $19,911 | (2)%" in text
    found = sec._passages(text, "Greater China traffic", most=1)
    assert "lower traffic" in found[0]["text"] and len(found) == 1
    assert sec._passages(text, "zebra") == []


def _summary(*reports: tuple[str, str]) -> bytes:
    rows = "".join(f"<Report><HtmlFileName>R{i}.htm</HtmlFileName><ShortName>{n}</ShortName><MenuCategory>{c}</MenuCategory></Report>" for i, (n, c) in enumerate(reports, 1))
    return f"<FilingSummary><MyReports>{rows}</MyReports></FilingSummary>".encode()


@pytest.mark.parametrize(
    ("names", "income", "balance", "cash"),
    [
        (["Consolidated Statements of Comprehensive Income", "Consolidated Statements of Income", "Consolidated Balance Sheets (Parenthetical)", "Consolidated Balance Sheets", "Consolidated Statements of Cash Flows"], "R2.htm", "R4.htm", "R5.htm"),
        (["CONSOLIDATED STATEMENTS OF FINANCIAL POSITION", "CONSOLIDATED STATEMENTS OF PROFIT OR LOSS AND OTHER COMPREHENSIVE INCOME", "CONSOLIDATED STATEMENTS OF CHANGES IN EQUITY", "CONSOLIDATED STATEMENTS OF CASH FLOWS"], "R2.htm", "R1.htm", "R4.htm"),
    ],
)
def test_a_statement_is_found_by_what_it_is_called(names, income, balance, cash) -> None:
    summary = _summary(*((n, "Statements") for n in names), ("Income Taxes", "Notes"))
    assert [sec._statement_file(summary, s) for s in ("income", "balance", "cash_flow")] == [income, balance, cash]
    assert sec._statement_file(_summary(("Income Taxes", "Notes")), "income") is None


def test_a_statement_comes_without_the_definitions_below_it() -> None:
    body = b"<html><table class='report'><tr><th>12 Months Ended</th></tr><tr><td>Hardware</td><td>[1]</td><td>$ 868</td></tr></table><table class='authRefData'><tr><td>Definition</td></tr></table></html>"
    assert sec._statement_text(body) == "12 Months Ended\nHardware | [1] | $ 868"


def test_only_choices_to_trade_look_like_it() -> None:
    form = b"""junk<ownershipDocument><aff10b5One>1</aff10b5One><reportingOwner><reportingOwnerId><rptOwnerName>DOE J</rptOwnerName></reportingOwnerId>
      <reportingOwnerRelationship><isDirector>1</isDirector></reportingOwnerRelationship></reportingOwner><nonDerivativeTable><nonDerivativeTransaction>
      <transactionDate><value>2026-01-05</value></transactionDate><transactionCoding><transactionCode>S</transactionCode></transactionCoding>
      <transactionAmounts><transactionShares><value>100</value></transactionShares><transactionPricePerShare><value>2.5</value></transactionPricePerShare>
      <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""
    (row,) = sec._insider_rows(form)
    assert row["title"] == "Director" and row["value"] == 250.0 and row["planned_10b5_1"] and not row["acquired"] and row["what"] == "sold on the market"


@pytest.fixture
def edgar(monkeypatch):
    """EDGAR with one company, and no cache."""
    class Asked(list):
        pages: dict

    asked = Asked()
    year = {"form": "10-K", "filed": "2026-02-01", "fy": 2025, "fp": "FY", "accn": "0001-26-000001"}

    def annual(value):
        return {"units": {"USD": [{**year, "start": "2025-01-01", "end": "2025-12-31", "val": value}]}}

    pages = {
        "company_tickers.json": {"0": {"cik_str": 7, "ticker": "CO", "title": "Co Inc"}},
        "CIK0000000007.json": {"name": "Co", "filings": {"recent": {
            "accessionNumber": ["0001-26-000001"], "form": ["10-K"], "filingDate": ["2026-02-01"], "acceptanceDateTime": ["2026-02-01T21:00:00.000Z"],
            "reportDate": ["2025-12-31"], "items": [""], "primaryDocument": ["co.htm"], "primaryDocDescription": ["10-K"]}}},
        "facts": {"facts": {"us-gaap": {"Revenues": annual(200), "GrossProfit": annual(80), "NetIncomeLoss": annual(20),
                                        "NetCashProvidedByUsedInOperatingActivities": annual(50), "PaymentsToAcquirePropertyPlantAndEquipment": annual(10)}}},
    }

    async def fake(self, url, *, params=None, headers=None):
        asked.append((url, headers["User-Agent"]))
        return pages["facts" if "companyfacts" in url else url.rsplit("/", 1)[-1]]

    async def page(self, url, *, params=None, headers=None):
        if (name := url.rsplit("/", 1)[-1]) not in pages:
            raise SourceError("not_found", "no such page")
        return pages[name].encode()

    async def identity(user_id):
        return "Jane jane@real.com" if user_id else None

    asked.pages = pages
    monkeypatch.setattr(Source, "json", fake)
    monkeypatch.setattr(Source, "get", page)
    monkeypatch.setattr(sec, "saved_identity", identity)
    monkeypatch.setattr(source, "_redis", lambda: None)
    return asked


@pytest.mark.asyncio
async def test_financials_answer_for_the_companies_that_exist_and_name_the_one_that_does_not(edgar) -> None:
    out = await open_data.call("sec_financials", {"symbols": ["co", "NOPE"]}, "u")
    (row,) = out["data"]
    assert row["symbol"] == "CO" and row["fiscal_label"] == "FY2025" and row["gross_margin"] == 0.4 and row["free_cashflow"] == 40 and row["fcf_margin"] == 0.2
    assert row["source_url"].endswith("/data/7/000126000001/") and "operating_income" in out["not_tagged"]["CO"]
    assert list(out["failed"]) == ["NOPE"] and out["count"] == 1
    assert "jane" not in str(out).lower()


@pytest.mark.asyncio
async def test_revenue_is_the_top_line_of_the_income_statement_not_a_larger_total(edgar) -> None:
    contract = "RevenueFromContractWithCustomerExcludingAssessedTax"
    fact = edgar.pages["facts"]["facts"]["us-gaap"]["Revenues"]["units"]["USD"][0]
    edgar.pages["facts"]["facts"]["us-gaap"][contract] = {"units": {"USD": [{**fact, "val": 160}]}}
    edgar.pages["FilingSummary.xml"] = "<Report><HtmlFileName>R4.htm</HtmlFileName><ShortName>Statements of Operations</ShortName><MenuCategory>Statements</MenuCategory></Report>"
    edgar.pages["R4.htm"] = (
        '<table class="report"><tr><th class="tl" rowspan="2"><strong>Operations - USD ($)</strong></th><th class="th">12 Months Ended</th></tr><tr><th class="th"><div>Dec. 31, 2025</div></th></tr>'
        f"""<tr><td class="pl"><a onclick="Show.showAR( this, 'defref_us-gaap_{contract}', window );">Net revenues</a></td><td class="nump">160<span></span></td></tr></table>""")
    (row,) = (await open_data.call("sec_financials", {"symbols": ["CO"]}, "u"))["data"]
    assert row["revenue"] == 160 and row["tags"]["revenue"] == contract


def _income_page(spans, *values):
    heads = "".join(f'<th class="th">{m} Months Ended</th>' for m, _ in spans)
    days = "".join(f'<th class="th"><div>{d}</div></th>' for _, d in spans)
    cells = "".join(f'<td class="nump">{v}<span></span></td>' for v in values)
    return (f'<table class="report"><tr><th class="tl" rowspan="2"><strong>Operations - USD ($)</strong></th>{heads}</tr><tr>{days}</tr>'
            f"""<tr><td class="pl"><a onclick="Show.showAR( this, 'defref_us-gaap_NetIncomeLoss', window );">Net income</a></td>{cells}</tr></table>""")


@pytest.fixture
def fourth_quarter(edgar, monkeypatch):
    """The annual report tags the whole year's net income as its last quarter's."""
    recent = edgar.pages["CIK0000000007.json"]["filings"]["recent"]
    for key, value in {"accessionNumber": "0001-25-000009", "form": "10-Q", "filingDate": "2025-11-01", "acceptanceDateTime": "2025-11-01T21:00:00.000Z", "reportDate": "2025-09-30",
                       "items": "", "primaryDocument": "q.htm", "primaryDocDescription": "10-Q"}.items():
        recent[key].append(value)
    rows = edgar.pages["facts"]["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]
    rows += [{**rows[0], "start": "2025-10-01"}] + [{"accn": "0001-25-000009", "form": "10-Q", "start": start, "end": "2025-09-30", "val": value} for start, value in (("2025-07-01", 6), ("2025-01-01", 15))]
    listed = "<Report><HtmlFileName>R4.htm</HtmlFileName><ShortName>Statements of Operations</ShortName><MenuCategory>Statements</MenuCategory></Report>"
    filed = {"000126000001": _income_page([(12, "Dec. 31, 2025")], 20), "000125000009": _income_page([(3, "Sep. 30, 2025"), (9, "Sep. 30, 2025")], 6, 15)}

    async def page(self, url, *, params=None, headers=None):
        accession, name = url.rsplit("/", 2)[1:]
        if accession not in filed:
            raise SourceError("not_found", "no such page")
        return (listed if name == "FilingSummary.xml" else filed[accession]).encode()

    monkeypatch.setattr(Source, "get", page)
    return filed


@pytest.mark.asyncio
async def test_a_year_tagged_as_a_quarter_gives_way_to_the_statements(fourth_quarter) -> None:
    out = await open_data.call("sec_financials", {"symbols": ["CO"], "period": "quarter"}, "u")
    assert [r["net_income"] for r in out["data"]] == [6, 5] and "net_income" in out["data"][-1]["derived"] and "not_checked" not in out


@pytest.mark.asyncio
async def test_quarters_not_checked_are_given_as_filed_and_said_to_be(fourth_quarter, monkeypatch) -> None:
    ask = {"symbols": ["CO"], "period": "quarter"}
    # Without an identity the archive does not answer.
    out = await open_data.call("sec_financials", ask, None)
    assert out["data"][-1]["net_income"] == 20 and out["not_checked"] == ["CO"]
    # One report's pages missing.
    kept = fourth_quarter.pop("000125000009")
    assert (await open_data.call("sec_financials", ask, "u"))["not_checked"] == ["CO"]
    # Out of time.
    fourth_quarter["000125000009"] = kept
    monkeypatch.setattr(sec, "_CHECK_WITHIN_S", 0)
    assert (await open_data.call("sec_financials", ask, "u"))["not_checked"] == ["CO"]


@pytest.mark.asyncio
async def test_a_current_report_brings_its_release_and_an_old_filing_is_found(monkeypatch) -> None:
    """Live runs fetched both from SEC themselves, under a made-up email."""
    keys = ("accessionNumber", "form", "filingDate", "acceptanceDateTime", "reportDate", "items", "primaryDocument", "primaryDocDescription")

    def listed(accession, form, document):
        return {k: [v] for k, v in zip(keys, (accession, form, "2026-01-01", "2026-01-01T21:00:00.000Z", "2025-12-31", "2.02", document, form), strict=True)}

    pages = {
        "company_tickers.json": {"0": {"cik_str": 7, "ticker": "CO", "title": "Co Inc"}},
        "CIK0000000007.json": {"name": "Co", "filings": {"recent": listed("0001-26-000002", "8-K", "cover.htm"), "files": [{"name": "old.json"}]}},
        "old.json": listed("0001-13-000009", "10-K", "old.htm"),
        "cover.htm": b"<p>Exhibit 99.1 is attached.</p>", "ex99.htm": b"<p>Comparable sales rose 4%.</p>", "old.htm": b"<p>Equity income in 2013.</p>",
        "0001-26-000002-index-headers.html": b"&lt;TYPE&gt;8-K\n&lt;FILENAME&gt;cover.htm\n&lt;TYPE&gt;EX-99.1\n&lt;FILENAME&gt;ex99.htm\n&lt;TYPE&gt;EX-10.1\n&lt;FILENAME&gt;deal.htm",
    }

    async def fake(self, url, *, params=None, headers=None):
        return pages[url.rsplit("/", 1)[-1]]

    async def identity(user_id):
        return "Jane jane@real.com"

    monkeypatch.setattr(Source, "json", fake)
    monkeypatch.setattr(Source, "get", fake)
    monkeypatch.setattr(sec, "saved_identity", identity)
    monkeypatch.setattr(source, "_redis", lambda: None)
    (release,) = (await open_data.call("sec_filing_text", {"symbol": "CO", "form": "8-K"}, "u"))["data"]
    assert "is attached" in release["text"] and "Comparable sales rose 4%" in release["text"] and "/ex99.htm]" in release["text"]
    old = await open_data.call("sec_filing_text", {"symbol": "CO", "accession": "0001-13-000009"}, "u")
    assert old["form"] == "10-K" and "2013" in old["data"][0]["text"]
    assert (await open_data.call("sec_filing_text", {"symbol": "CO", "accession": "0009-13-000009"}, "u"))["error"] == "not_found"


@pytest.mark.asyncio
async def test_nothing_found_or_asked_wrongly_is_an_error_envelope(edgar) -> None:
    assert (await open_data.call("sec_financials", {"symbols": ["NOPE"]}, "u"))["error"] == "not_found"
    assert (await open_data.call("sec_financials", {"symbols": ["CO"], "count": 99}, "u"))["error"] == "invalid_argument"
    assert (await open_data.call("sec_nothing", {}, "u"))["error"] == "invalid_argument"
    # The archive wants a name and email; without a saved one nothing is asked of it.
    before = len(edgar)
    assert (await open_data.call("sec_filing_text", {"symbol": "CO"}, None))["error"] == "client_unavailable"
    assert not any("/Archives/" in url for url, _ in edgar[before:])


@pytest.mark.asyncio
async def test_a_source_reads_only_its_own_hosts_and_rests_after_failing(monkeypatch) -> None:
    asked = []

    class Down:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def get(self, url, **_):
            asked.append(url)
            raise source.httpx.ConnectError("no route to secret-host")

    monkeypatch.setattr(source.httpx, "AsyncClient", Down)
    monkeypatch.setattr(source, "_redis", lambda: None)

    async def at_once(_):
        return None

    monkeypatch.setattr(source.asyncio, "sleep", at_once)
    down = Source("Test", hosts=frozenset({"ok.com"}))
    with pytest.raises(SourceError) as refused:
        await down.get("https://evil.com/x")
    assert refused.value.code == "invalid_argument" and not asked
    for _ in range(4):
        with pytest.raises(SourceError) as failed:
            await down.get("https://ok.com/x")
        assert "secret-host" not in failed.value.detail
    tried = len(asked)
    with pytest.raises(SourceError, match="not asked again"):
        await down.get("https://ok.com/x")
    assert len(asked) == tried
