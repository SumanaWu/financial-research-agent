"""Pure research contracts, SEC fact selection and report validation."""

import contextvars
import hashlib
import json
import math
import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator


# A chosen research range spans one to ten years. Without a start the research
# keeps its original window: the last eight fiscal quarters and the last three
# fiscal years before the cutoff (about two years).
MIN_RANGE_YEARS = 1
MAX_RANGE_YEARS = 10
DEFAULT_QUARTERS = 8
MAX_QUARTERS = 40
MAX_PEERS = 4


def years_before(day, years):
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # 29 February
        return day.replace(year=day.year - years, day=28)


class ResearchRequest(BaseModel):
    cik: str
    as_of: date
    start: date | None = None
    cutoff_at: datetime | None = None
    full_research: bool = False
    focus: str = Field(default="", max_length=2000)
    # Peer companies compared with this one (the company-research workflow collects them too).
    peers: list[str] = Field(default_factory=list, max_length=MAX_PEERS)

    @field_validator("peers", mode="before")
    @classmethod
    def normalize_peers(cls, value):
        if value is None:
            return []
        cleaned = []
        for item in value:
            text = str(item).strip()
            if not text.isascii() or not text.isdigit() or not 1 <= len(text) <= 10:
                raise ValueError("Peer CIKs must contain 1–10 ASCII digits")
            text = text.zfill(10)
            if text not in cleaned:
                cleaned.append(text)
        return cleaned

    @model_validator(mode="after")
    def validate_range(self):
        if self.cik in self.peers:
            raise ValueError("A company cannot be its own peer")
        if self.start is None:
            return self
        if self.start >= self.as_of:
            raise ValueError("The research start must be before the as-of date")
        if self.start > years_before(self.as_of, MIN_RANGE_YEARS):
            raise ValueError("The research range must span at least one year")
        if self.start < years_before(self.as_of, MAX_RANGE_YEARS):
            raise ValueError("The research range can span at most ten years")
        return self

    @field_validator("focus", mode="before")
    @classmethod
    def normalize_focus(cls, value):
        return "" if value is None else value

    @field_validator("cik")
    @classmethod
    def validate_cik(cls, value):
        if not value.isascii() or not value.isdigit() or not 1 <= len(value) <= 10:
            raise ValueError("CIK must contain 1–10 ASCII digits")
        return value.zfill(10)

    @field_validator("cutoff_at")
    @classmethod
    def validate_cutoff(cls, value):
        if value is not None and value.tzinfo is None:
            raise ValueError("cutoff_at requires a timezone")
        return value

    @field_validator("as_of")
    @classmethod
    def validate_date(cls, value):
        if value > datetime.now(ZoneInfo("America/New_York")).date():
            raise ValueError("Future research dates are not supported")
        return value


def cutoff(spec):
    end = datetime.combine(spec.as_of, time.max, ZoneInfo("America/New_York"))
    captured = spec.cutoff_at or datetime.now(UTC)
    if captured.tzinfo is None:
        raise ValueError("cutoff_at requires a timezone")
    return min(end, captured)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


TAGS = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        # Banks report total net revenue net of interest expense.
        "RevenuesNetOfInterestExpense",
        # Utilities; some of their income is not a contract with a customer.
        "RegulatedAndUnregulatedOperatingRevenue",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
    ],
    "net_income": ["NetIncomeLoss"],
    "assets": ["Assets"],
    "liabilities": ["Liabilities"],
    "equity": ["StockholdersEquity"],
    "operating_cashflow": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
}


# Some companies (Coca-Cola among them) never tag total liabilities; it is then
# total liabilities and equity minus equity, from the same filing.
LSE_TAG = "LiabilitiesAndStockholdersEquity"
# Equity attributable to the parent leaves out minority holders, so assets
# balance against liabilities, equity and this.
NCI_TAG = "MinorityInterest"
ALL_EQUITY_TAG = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
# Interests the holder can put back to the company stand between liabilities and
# equity on the balance sheet ("mezzanine"), and are in neither total.
MEZZANINE_TAGS = [
    "RedeemableNoncontrollingInterestEquityCarryingAmount",
    "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",
    "TemporaryEquityCarryingAmountAttributableToParent",
    "RedeemableNoncontrollingInterestEquityCommonCarryingAmount",
    "RedeemableNoncontrollingInterestEquityPreferredCarryingAmount",
    "RedeemableNoncontrollingInterestEquityOtherCarryingAmount",
    "RedeemableNoncontrollingInterestEquityRedemptionValue",
    "RedeemableNoncontrollingInterestEquityFairValue",
]
# More line items, shown when the company tags them. A missing one is not a
# data gap: banks, for instance, report no gross profit. The tag a value came
# from is kept on its observation and shown with the figure.
RESTRICTED_CASH = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
EXTRA_TAGS = {
    "cost_of_revenue": ["CostOfRevenue", "CostOfGoodsAndServicesSold"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "d_and_a": [
        "DepreciationDepletionAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
        "DepreciationAndAmortization",
    ],
    "buybacks": ["PaymentsForRepurchaseOfCommonStock"],
    "dividends": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"],
    "sbc": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
    # Cash, cash equivalents and short-term investments where the company
    # tags the total; otherwise cash and cash equivalents alone; last, the
    # total with restricted cash, which some tag alone.
    "cash": ["CashCashEquivalentsAndShortTermInvestments", "CashAndCashEquivalentsAtCarryingValue", RESTRICTED_CASH],
    # Total debt where tagged; otherwise long-term debt, completed below with
    # the current portion and short-term borrowings (see _debt_total).
    "debt": [
        "DebtLongtermAndShorttermCombinedAmount",
        "LongTermDebt",
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
        "LongTermDebtNoncurrent",
        "LongTermDebtAndCapitalLeaseObligations",
    ],
    "debt_current": ["LongTermDebtCurrent", "DebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "short_borrowings": ["ShortTermBorrowings", "CommercialPaper"],
    # Beside commercial paper, other short-term borrowings a company tags apart.
    "other_short_borrowings": ["OtherShortTermBorrowings"],
    "short_investments": ["ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    # Banks and lenders (shown only for them; see INDUSTRY_METRICS).
    "net_interest_income": ["InterestIncomeExpenseNet"],
    "noninterest_income": ["NoninterestIncome"],
    "noninterest_expense": ["NoninterestExpense"],
    "provision": [
        "ProvisionForLoanLeaseAndOtherLosses",
        "ProvisionForCreditLossExpenseReversal",
        "CreditLossExpenseReversal",
        "ProvisionForLoanAndLeaseLosses",
    ],
    "deposits": ["Deposits"],
    # Loans before the allowance, so the loan-to-deposit ratio uses gross loans.
    "loans": [
        "FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss",
        "LoansAndLeasesReceivableNetOfDeferredIncome",
        "LoansAndLeasesReceivableNetReportedAmount",
    ],
    # Insurers.
    "premiums": ["PremiumsEarnedNet", "PremiumsEarnedNetPropertyAndCasualty", "SupplementaryInsuranceInformationPremiumRevenue"],
    "claims": ["PolicyholderBenefitsAndClaimsIncurredNet", "IncurredClaimsPropertyCasualtyAndLiability"],
}
EXTRA_INSTANT = ("cash", "debt", "deposits", "loans", "debt_current", "short_borrowings", "other_short_borrowings", "short_investments")
# Long-term debt tags that include the current portion, and those that do not.
DEBT_WITH_CURRENT = ("LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities")
DEBT_WITHOUT_CURRENT = ("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations", "NoncurrentPortionOfNoncurrentBorrowings")

# The same line items in the IFRS taxonomy (foreign private issuers filing
# 20-F). Tags a company does not use are simply not found.
IFRS_TAGS = {
    # The last one is a bank's total income line; it may count other income, so
    # it is only read where the filing tags none of the others.
    "revenue": ["Revenue", "RevenueFromContractsWithCustomers", "RevenueFromSaleOfGoods", "RevenueAndOperatingIncome"],
    "net_income": ["ProfitLossAttributableToOwnersOfParent", "ProfitLoss"],
    "assets": ["Assets"],
    "liabilities": ["Liabilities"],
    "equity": ["EquityAttributableToOwnersOfParent", "Equity"],
    "operating_cashflow": ["CashFlowsFromUsedInOperatingActivities"],
    "capex": ["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "PurchaseOfPropertyPlantAndEquipment"],
    "cost_of_revenue": ["CostOfSales"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["ProfitLossFromOperatingActivities"],
    "d_and_a": ["DepreciationAndAmortisationExpense", "AdjustmentsForDepreciationAndAmortisationExpense"],
    "buybacks": ["PaymentsToAcquireOrRedeemEntitysShares"],
    "dividends": ["DividendsPaidClassifiedAsFinancingActivities", "DividendsPaid"],
    "cash": ["CashAndCashEquivalents"],
    "debt": ["LongtermBorrowings", "Borrowings", "NoncurrentPortionOfNoncurrentBorrowings"],
    "debt_current": ["CurrentPortionOfLongtermBorrowings"],
    "short_borrowings": ["ShorttermBorrowings", "CurrentBorrowings"],
    "short_investments": ["CurrentFinancialAssetsAtFairValueThroughProfitOrLoss", "ShorttermDepositsNotClassifiedAsCashEquivalents"],
}
ANNUAL_FORMS = ("10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A")
QUARTERLY_FORMS = ("10-Q", "10-Q/A")


def facts_profile(companyfacts) -> dict:
    """Which taxonomy and currency a company reports in: the taxonomy that
    holds its revenue or assets (us-gaap, else ifrs-full), and the unit most
    of those facts use (its reporting currency, not a convenience translation)."""
    facts = (companyfacts or {}).get("facts") or {}
    for taxonomy, tags in (("us-gaap", TAGS), ("ifrs-full", IFRS_TAGS)):
        group = facts.get(taxonomy) or {}
        counts = {}
        for metric in ("revenue", "assets", "net_income"):
            for tag in tags.get(metric, []):
                for unit, rows in ((group.get(tag) or {}).get("units") or {}).items():
                    if unit.isalpha() and unit.isupper() and len(unit) == 3:
                        counts[unit] = counts.get(unit, 0) + len(rows)
        if counts:
            return {"taxonomy": taxonomy, "currency": max(sorted(counts), key=lambda u: counts[u])}
    return {"taxonomy": "us-gaap", "currency": "USD"}


def tag_table(taxonomy):
    if taxonomy == "ifrs-full":
        return {**IFRS_TAGS, "noncontrolling_interest": ["NoncontrollingInterests"]}
    return _SELECT_TAGS
# Measures that mean nothing for a bank or insurer, shown as "not applicable".
NOT_FOR_FINANCIALS = ("gross_profit", "gross_margin", "operating_margin", "ebitda", "cost_of_revenue")
_SELECT_TAGS = {**TAGS, **EXTRA_TAGS, "_lse": [LSE_TAG], "_all_equity": [ALL_EQUITY_TAG],
                "noncontrolling_interest": [NCI_TAG], "mezzanine_equity": MEZZANINE_TAGS}
_INSTANT = ("assets", "liabilities", "equity", "_lse", "_all_equity", "noncontrolling_interest", "mezzanine_equity", *EXTRA_INSTANT)


# What customers' contracts bring in is not the revenue of a company that also
# leases, insures or lends, nor of one that gives rebates or hedges its prices.
CONTRACT_REVENUE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax")


def _contracts_only(companyfacts, taxonomy, currency, eligible):
    """(filing, start, end) where the filing also tags the total, so that the
    contract figure is not the company's revenue. A larger figure under a
    total's tag is the total; a smaller one is when the company uses that tag
    in its quarterly reports too, which have the statement but few notes."""
    group = (companyfacts.get("facts") or {}).get(taxonomy) or {}

    def facts(tag):
        for fact in ((group.get(tag) or {}).get("units") or {}).get(currency, []):
            if fact.get("accn") in eligible and isinstance(fact.get("val"), (int, float)):
                yield (fact["accn"], fact.get("start"), fact.get("end")), fact["val"]

    contracts = {}
    for tag in CONTRACT_REVENUE:
        for key, value in facts(tag):
            contracts[key] = max(value, contracts.get(key, value))
    found = set()
    for tag in TAGS["revenue"]:
        if tag not in CONTRACT_REVENUE:
            totals = list(facts(tag))
            on_statement = any(eligible[key[0]].get("form") in QUARTERLY_FORMS for key, _ in totals)
            found |= {key for key, value in totals if key in contracts and (value > contracts[key] or (on_statement and value < contracts[key]))}
    return found


_ALL_NET_INCOME = "ProfitLoss"
_OTHERS_INCOME = "NetIncomeLossAttributableToNoncontrollingInterest"
_OTHERS_INCOME_PARTS = ("NetIncomeLossAttributableToNonredeemableNoncontrollingInterest", "NetIncomeLossAttributableToRedeemableNoncontrollingInterest")


def with_own_share(companyfacts, currency="USD"):
    """The facts, with the net income and equity of the company's own
    shareholders filled in where a filing tags only the total. The share of
    minority owners is taken off; where there are such owners and the filing
    does not say what they earned, the figure stays missing. A filled fact
    names the tag it was read from."""
    group = (companyfacts.get("facts") or {}).get("us-gaap") or {}

    def rows(tag):
        return ((group.get(tag) or {}).get("units") or {}).get(currency) or []

    def by_period(tag):
        return {(f.get("accn"), f.get("start"), f.get("end")): f["val"] for f in rows(tag) if isinstance(f.get("val"), (int, float))}

    others_equity = by_period(NCI_TAG)
    others_income, parts = by_period(_OTHERS_INCOME), [by_period(tag) for tag in _OTHERS_INCOME_PARTS]

    # Filings that show minority owners anywhere: there, no share for a period
    # means it was not said, not that there was none.
    shared = {key[0] for found in (others_equity, others_income, *parts) for key, value in found.items() if value}

    def net_income(key):
        if key in others_income:
            return others_income[key]
        if all(key in part for part in parts):
            return sum(part[key] for part in parts)
        return None if key[0] in shared else 0

    def equity(key):
        return others_equity.get(key, None if key[0] in shared else 0)

    filled = {}
    for own, sources in (
        ("NetIncomeLoss", ((_ALL_NET_INCOME, net_income), ("NetIncomeLossAvailableToCommonStockholdersBasic", lambda key: 0))),
        ("StockholdersEquity", (("PartnersCapital", lambda key: 0), (ALL_EQUITY_TAG, equity))),
    ):
        known, more = set(by_period(own)), []
        for tag, others in sources:
            for fact in rows(tag):
                key = (fact.get("accn"), fact.get("start"), fact.get("end"))
                share = others(key) if isinstance(fact.get("val"), (int, float)) and key not in known else None
                if share is not None:
                    known.add(key)
                    more.append({**fact, "val": fact["val"] - share, "tag": tag, **({"derived": f"{tag} − minority owners' share"} if share else {})})
        if more:
            filled[own] = {"units": {currency: [*rows(own), *more]}}
    return {**companyfacts, "facts": {**companyfacts["facts"], "us-gaap": {**group, **filled}}} if filled else companyfacts


# What the company's own total covers and no standard tag names may be this
# share of its assets; more is a misread figure, not an item left out.
UNNAMED_SHARE = 0.05


def rounding(*values) -> float:
    """What a sum of figures may be off by because each was rounded: three of
    the unit they are all written in, or, where one is written more finely than
    another, one of each figure's own unit. A round figure of a small company
    may look coarser than it is, so the second stays under a ten-thousandth."""
    def unit(*some):
        return next((unit for unit in (1e6, 1e5, 1e3) if all(v % unit == 0 for v in some)), 0)

    return max(3 * unit(*values), min(sum(unit(v) for v in values), max(abs(v) for v in values) * 1e-4))


def _name_the_rest(result):
    """Annual observations: what stands between liabilities and the parent's
    equity where the filing gives it no standard tag of its own. The minority
    share is total equity less the parent's; anything else is read from the
    company's own total, only where that total equals its assets."""
    at = {(r["metric"], r["end"]): r for r in result}
    out = [r for r in result if r["metric"] not in ("_lse", "_all_equity")]
    for end in sorted({r["end"] for r in result}):
        found = [at.get((m, end)) for m in ("assets", "liabilities", "equity", "_lse")]
        if not all(found) or len({r["accession"] for r in found}) > 1:
            continue
        assets, liabilities, equity, total = (r["value"] for r in found)
        others, held = at.get(("noncontrolling_interest", end)), at.get(("mezzanine_equity", end))
        rest = assets - liabilities - equity - sum(r["value"] for r in (others, held) if r)
        slack = max(1, assets * 1e-6, rounding(assets, liabilities, equity))
        if held and abs(rest) > slack and abs(rest + held["value"]) <= slack:
            # The sheet balances without it: a value told in a note, such as what
            # units kept inside equity could be redeemed for.
            out, held, rest = [r for r in out if r is not held], None, 0
        everyone = at.get(("_all_equity", end))
        share = everyone["value"] - equity if everyone and everyone["accession"] == found[0]["accession"] else 0
        if not others and abs(rest) > slack and abs(rest - share) < abs(rest):
            rest -= share
            out.append({**everyone, "metric": "noncontrolling_interest", "value": share, "derived": f"{ALL_EQUITY_TAG} − {found[2]['tag']}"})
        if total == assets and slack < rest <= assets * UNNAMED_SHARE:
            out = [r for r in out if r is not held]
            out.append({**found[3], "metric": "mezzanine_equity", "value": rest + (held["value"] if held else 0),
                        "derived": f"{LSE_TAG} − liabilities − equity"})
    return out


def _derive_liabilities(result):
    """Annual observations: add liabilities = L&SE - equity where none is tagged."""
    totals = {r["end"]: r for r in result if r["metric"] == "_lse"}
    result = _name_the_rest(result)
    tagged = {r["end"] for r in result if r["metric"] == "liabilities"}
    derived = set()
    for equity in [r for r in result if r["metric"] == "equity"]:
        total = totals.get(equity["end"])
        if equity["end"] in tagged or not total or total["accession"] != equity["accession"]:
            continue
        derived.add(equity["end"])
        result.append(
            {
                **total,
                "metric": "liabilities",
                "value": total["value"] - equity["value"],
                "derived": f"{LSE_TAG} − {equity['tag']}",
            }
        )
    # A derived liabilities figure already holds the interests of others.
    return [r for r in result if not (r["metric"] in ("noncontrolling_interest", "mezzanine_equity") and r["end"] in derived)]


def _same_close(end, reported):
    if not reported:
        return False
    return end == reported or abs((date.fromisoformat(end) - date.fromisoformat(reported)).days) <= 7


def select_facts(companyfacts, filings, end, *, annual=True, profile=None):
    """Select only facts tied to eligible accessions, never latest frame values.

    Annual facts come from annual reports (10-K, 20-F, 40-F and amendments);
    a 40-F filer whose annual figures are tagged only on a 6-K is read from
    the 6-K facts marked as the full year (fp FY). Facts are read in the
    company's taxonomy and reporting currency (``facts_profile``)."""
    profile = profile or facts_profile(companyfacts)
    taxonomy, currency = profile["taxonomy"], profile["currency"]
    companyfacts = with_own_share(companyfacts, currency)
    forty_f = any((f.get("form") or "").startswith("40-F") for f in filings)
    forms = ANNUAL_FORMS + QUARTERLY_FORMS + (("6-K", "6-K/A") if forty_f and annual else ())
    eligible = {}
    for filing in filings:
        accepted = filing.get("acceptanceDateTime")
        if not accepted:
            continue
        stamp = datetime.fromisoformat(accepted)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=ZoneInfo("America/New_York"))
        if stamp <= end and filing.get("form") in forms:
            eligible[filing["accessionNumber"]] = filing
    contracts_only = _contracts_only(companyfacts, taxonomy, currency, eligible)
    result = []
    for metric, tags in tag_table(taxonomy).items():
        candidates = {}
        for rank, tag in enumerate(tags):
            records = (
                companyfacts.get("facts", {})
                .get(taxonomy, {})
                .get(tag, {})
                .get("units", {})
                .get(currency, [])
            )
            for fact in records:
                filing = eligible.get(fact.get("accn"))
                if not filing or fact.get("end", "") > end.date().isoformat():
                    continue
                if tag in CONTRACT_REVENUE and (fact["accn"], fact.get("start"), fact["end"]) in contracts_only:
                    continue
                value = fact.get("val")
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                ):
                    continue
                # Duration facts must be annual; instant facts must come from an annual filing.
                full_year_6k = filing["form"].startswith("6-K") and fact.get("fp") == "FY"
                if not (full_year_6k or filing["form"] in (ANNUAL_FORMS if annual else QUARTERLY_FORMS)):
                    continue
                if metric in _INSTANT:
                    if fact.get("start"):
                        continue
                    # Do not mix quarterly instants into annual comparison columns.
                    # A 52/53-week year's cover may name the exact last day and
                    # its statements the month's end.
                    if not _same_close(fact["end"], filing.get("reportDate")) and not full_year_6k:
                        continue
                else:
                    if not fact.get("start"):
                        continue
                    days = (
                        date.fromisoformat(fact["end"])
                        - date.fromisoformat(fact["start"])
                    ).days
                    if not ((330 <= days <= 380) if annual else (60 <= days <= 120)):
                        continue
                key = (fact.get("start"), fact["end"])
                order = (filing["acceptanceDateTime"], -rank)
                if key not in candidates or order > candidates[key][0]:
                    candidates[key] = (
                        order,
                        {
                            "metric": metric,
                            "value": value,
                            "unit": currency,
                            "start": fact.get("start"),
                            "end": fact["end"],
                            "tag": fact.get("tag", tag),
                            "accession": fact["accn"],
                            "published_at": filing["acceptanceDateTime"],
                            "source_id": fact["accn"] + ":" + fact.get("tag", tag) + ":" + fact["end"],
                            **({"derived": fact["derived"]} if fact.get("derived") else {}),
                        },
                    )
        result.extend(item[1] for item in candidates.values())
    return sorted(_derive_liabilities(result), key=lambda r: (r["end"], r["metric"]))


def annual_periods(observations, start=None):
    """Fiscal-year ends shown in the research, plus the year before the first
    (kept only as the base of its revenue growth)."""
    ends = sorted({r["end"] for r in observations})
    if start is None:
        return ends[-4:]
    first = str(start)
    shown = [e for e in ends if e >= first][-MAX_RANGE_YEARS:]
    if not shown:
        return []
    earlier = [e for e in ends if e < shown[0]]
    return earlier[-1:] + shown


def calculate(observations, start=None):
    periods = annual_periods(observations, start)
    rows = []
    previous = None
    for period in periods:
        values = {r["metric"]: r["value"] for r in observations if r["end"] == period}
        tags = {r["metric"]: r.get("tag") for r in observations if r["end"] == period}
        row = {"period": period, **values}
        revenue = values.get("revenue")
        income = values.get("net_income")
        assets, liabilities = values.get("assets"), values.get("liabilities")
        row["debt_ratio"] = (
            liabilities / assets if assets and liabilities is not None else None
        )
        row["cash_conversion"] = (
            values["operating_cashflow"] / income
            if income and "operating_cashflow" in values
            else None
        )
        row["net_margin"] = income / revenue if revenue and income is not None else None
        row["revenue_growth"] = (
            revenue / previous - 1
            if revenue is not None and previous and previous > 0
            else None
        )
        cfo, capex = values.get("operating_cashflow"), values.get("capex")
        row["free_cashflow"] = (
            cfo - capex
            if cfo is not None and capex is not None and capex >= 0
            else None
        )
        _extra_measures(row, values, tags)
        previous = revenue
        rows.append(row)
    if start is None:
        return rows[-3:]
    return [row for row in rows if row["period"] >= str(start)]


def _ratio(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator else None


def _debt_total(values, tags):
    """(total debt, how it was built) from the tags the company used.

    The combined tag is total debt. ``LongTermDebt`` includes the current
    portion, so only short-term borrowings and commercial paper are added;
    ``LongTermDebtNoncurrent`` excludes it, so the current portion is added
    too. Nothing is added twice, and a missing piece is said, not assumed."""
    tags = tags or {}
    debt = values.get("debt")
    if debt is None:
        return None, None
    tag = tags.get("debt") or ""
    if tag == "DebtLongtermAndShorttermCombinedAmount":
        return debt, "公司披露的债务合计"
    parts, total = ["长期债务"], debt
    noncurrent = tag in DEBT_WITHOUT_CURRENT
    if noncurrent and values.get("debt_current") is not None:
        total += values["debt_current"]
        parts.append("一年内到期部分")
    if values.get("short_borrowings") is not None:
        total += values["short_borrowings"]
        parts.append("短期借款" if tags.get("short_borrowings") == "ShortTermBorrowings" else "商业票据")
        if tags.get("short_borrowings") == "CommercialPaper" and values.get("other_short_borrowings") is not None:
            total += values["other_short_borrowings"]
            parts.append("其他短期借款")
    unsaid = "（未披露一年内到期部分）" if noncurrent and values.get("debt_current") is None else ""
    return total, " + ".join(parts) + unsaid


def _cash_total(values, tags):
    cash = values.get("cash")
    if cash is None:
        return None, None
    if (tags or {}).get("cash") == "CashCashEquivalentsAndShortTermInvestments":
        return cash, "现金、等价物及短期投资合计"
    held = "现金及等价物（含受限现金）" if (tags or {}).get("cash") == RESTRICTED_CASH else "现金及等价物"
    if values.get("short_investments") is not None:
        return cash + values["short_investments"], f"（{held} + 短期投资）"
    return cash, f"{held}（未单独披露短期投资）"


def _extra_measures(row, values, tags=None):
    """Margins, EBITDA, net debt, ROE and payout measures from the extra line items."""
    revenue = values.get("revenue")
    gross = values.get("gross_profit")
    if gross is None and revenue is not None and values.get("cost_of_revenue") is not None:
        # Revenue minus cost of revenue where gross profit is not tagged.
        gross = revenue - values["cost_of_revenue"]
        row["gross_profit"] = gross
        row["gross_profit_derived"] = True
    row["gross_margin"] = _ratio(gross, revenue)
    operating = values.get("operating_income")
    row["operating_margin"] = _ratio(operating, revenue)
    depreciation = values.get("d_and_a")
    row["ebitda"] = operating + depreciation if operating is not None and depreciation is not None else None
    debt, debt_basis = _debt_total(values, tags)
    cash, cash_basis = _cash_total(values, tags)
    row["debt_total"], row["cash_total"] = debt, cash
    if debt is not None:
        row["debt_total_basis"] = debt_basis
    row["net_debt"] = debt - cash if debt is not None and cash is not None else None
    if row["net_debt"] is not None:
        row["net_debt_basis"] = f"{debt_basis} − {cash_basis}"
    equity = values.get("equity")
    row["roe"] = _ratio(values.get("net_income"), equity) if equity and equity > 0 else None
    buybacks, dividends = values.get("buybacks"), values.get("dividends")
    fcf = row.get("free_cashflow")
    returned = None if buybacks is None and dividends is None else (buybacks or 0) + (dividends or 0)
    row["shareholder_return"] = returned
    row["payout_of_fcf"] = returned / fcf if returned is not None and fcf and fcf > 0 else None
    row["sbc_ratio"] = _ratio(values.get("sbc"), revenue)
    # Bank, lender and insurer measures. Year-end balances, not averages: the
    # filings' own averaged ratios (net interest margin, capital ratios) are
    # cited from their text, never rebuilt from period-end figures.
    # Many banks state no total: what they earn is the two lines they do state.
    parts = [values.get("net_interest_income"), values.get("noninterest_income")]
    row["net_revenue"] = sum(parts) if revenue is None and None not in parts else None
    earned = revenue if revenue is not None else row["net_revenue"]
    row["efficiency_ratio"] = _ratio(values.get("noninterest_expense"), earned) if values.get("noninterest_expense") is not None else None
    row["loan_to_deposit"] = _ratio(values.get("loans"), values.get("deposits"))
    row["provision_ratio"] = _ratio(values.get("provision"), values.get("loans"))
    assets = values.get("assets")
    row["roa"] = _ratio(values.get("net_income"), assets) if assets and assets > 0 else None
    row["loss_ratio"] = _ratio(values.get("claims"), values.get("premiums"))


def measure_inputs(key, row, inputs):
    """The line items a calculated measure of this row was made of."""
    if key == "efficiency_ratio" and row.get("net_revenue") is not None:
        return ("noninterest_expense", "net_interest_income", "noninterest_income")
    return inputs


def fiscal_year(end, start=None) -> int:
    """The year a fiscal year is named by: the calendar year it ends in, read a
    week early. A 52/53-week year closes on the weekday nearest December 31, so
    the one ending 2026-01-02 is fiscal 2025. ``start`` names a year that is
    still running, whose end is not known yet."""
    day = date.fromisoformat(start) + timedelta(days=364) if start else date.fromisoformat(end)
    return (day - timedelta(days=7)).year


def company_fiscal_years(companyfacts, accessions):
    """Period end -> the year the company itself names that fiscal year by, from
    its annual reports: a retailer's year to 2025-02-01 is its fiscal 2024."""
    last = {}
    for tags in (companyfacts.get("facts") or {}).values():
        for tag in ("Assets", "NetIncomeLoss", "ProfitLoss"):
            for rows in ((tags.get(tag) or {}).get("units") or {}).values():
                for row in rows:
                    if row.get("fp") == "FY" and row.get("fy") and row.get("accn") in accessions and str(row.get("form", "")).startswith(("10-K", "20-F", "40-F")):
                        last[row["accn"]] = max(last.get(row["accn"], ("", 0)), (row["end"], int(row["fy"])))
    return dict(sorted(last.values()))


# Year-over-year swings the analysis has to explain.
ANOMALY_METRICS = ("net_income", "operating_income", "operating_cashflow", "free_cashflow", "capex")
ANOMALY_CHANGE = 0.5
ANOMALY_SHARE_OF_REVENUE = 0.02


def anomalies(rows):
    """Items that moved more than 50% from the year before by more than 2% of revenue."""
    found = []
    for before, row in zip(rows, rows[1:]):
        revenue = row.get("revenue") or 0
        for metric in ANOMALY_METRICS:
            value, previous = row.get(metric), before.get(metric)
            if value is None or not previous:
                continue
            change = (value - previous) / abs(previous)
            if abs(change) >= ANOMALY_CHANGE and abs(value - previous) >= ANOMALY_SHARE_OF_REVENUE * abs(revenue):
                found.append(
                    {
                        "metric": metric,
                        "period": row["period"],
                        "previous_period": before["period"],
                        "value": value,
                        "previous": previous,
                        "change": round(change, 4),
                    }
                )
    return found


def other_interests(row) -> float:
    """What the balance sheet holds between liabilities and the parent's equity."""
    return (row.get("noncontrolling_interest") or 0) + (row.get("mezzanine_equity") or 0)


def validate_bundle(spec, observations, rows):
    errors = []
    end = cutoff(spec)
    # One reporting currency throughout (USD, or a foreign issuer's own).
    currencies = {item.get("unit") for item in observations}
    if len(currencies) > 1:
        errors.append("mixed_currency:" + ",".join(sorted(str(c) for c in currencies)))
    for item in observations:
        published = datetime.fromisoformat(item["published_at"])
        if published.tzinfo is None:
            published = published.replace(tzinfo=ZoneInfo("America/New_York"))
        unit = str(item.get("unit") or "")
        if not (len(unit) == 3 and unit.isalpha() and unit.isupper()) or not math.isfinite(item["value"]):
            errors.append("invalid_value:" + item["source_id"])
        if published > end:
            errors.append("future_source:" + item["source_id"])
    if rows != calculate(observations, spec.start):
        errors.append("calculation_mismatch")
    for row in rows:
        if all(k in row for k in ("assets", "liabilities", "equity")):
            delta = abs(row["assets"] - row["liabilities"] - row["equity"] - other_interests(row))
            if delta > max(1, abs(row["assets"]) * 1e-6, rounding(row["assets"], row["liabilities"], row["equity"])):
                errors.append("balance_sheet_mismatch:" + row["period"])
    gaps = [
        f"{row.get('period', 'unknown')}:{key}"
        for row in rows
        for key in TAGS
        if key not in row
    ]
    gaps += ["Balance sheet item without a standard tag:" + o["end"] for o in observations
             if o["metric"] == "mezzanine_equity" and o.get("derived") and any(o["end"] == row["period"] for row in rows)]
    for row in rows:
        if row.get("capex", 0) < 0:
            gaps.append("Unsupported capital expenditure sign:" + row["period"])
    if spec.start is None and len(rows) < 3:
        gaps.append("Fewer than three fiscal years available")
    elif spec.start is not None and len(rows) < 2:
        gaps.append("Fewer than two fiscal years in the research range")
    gaps.append(VALUATION_GAP)
    return {
        "state": "invalid" if errors else "partial" if rows else "blocked",
        "errors": errors,
        "gaps": gaps,
    }


# What a reader sees: analysts sometimes write their citation IDs or the
# folder's file names into the sentence itself; the sources list already
# carries the IDs, so the text keeps only words.
_FILE_WORDS = {
    "metrics.json": "财务指标表",
    "valuation.json": "估值表",
    "quarters.json": "季度数据",
    "observations.json": "申报数据",
    "peers.json": "同业对比表",
    "comparison.json": "新旧对照",
    "sources.json": "申报文件列表",
}
_FIELD_WORDS = {
    "revenue_growth": "收入增长率",
    "net_margin": "净利率",
    "free_cashflow": "自由现金流",
    "operating_cashflow": "经营现金流",
    "cash_conversion": "现金流转化率",
    "debt_ratio": "资产负债率",
    "net_income": "净利润",
    "fcf_yield": "自由现金流收益率",
    "market_cap": "市值",
    "metrics中": "财务指标中",
}
_ID_PATTERNS = (
    r"\d{10}-\d{2}-\d{6}(?:#[A-Za-z]+-p\d+|:[A-Za-z]+:\d{4}-\d{2}-\d{2})?",
    r"#(?:business|risk|mdna|press|table)-p\d+",
    r"\b(?:price|valuation):[A-Za-z0-9_.:-]*[A-Za-z0-9_]",
    r"evidence/[\w.-]+",
)


def reader_text(text):
    """Claim text without raw citation IDs or file names."""
    if not isinstance(text, str):
        return text
    for name, words in _FILE_WORDS.items():
        text = text.replace(name, words)
    for pattern in _ID_PATTERNS:
        text = re.sub(pattern, "", text)
    for name, words in _FIELD_WORDS.items():
        text = re.sub(rf"(?<![A-Za-z_]){name}(?![A-Za-z_])", words, text)
    text = re.sub(r"(?:来源|出处|见|source)[:：]?\s*(?=[）)\]】]|$)", "", text)
    text = re.sub(r"[，,、;；]\s*(?=[）)\]】])", "", text)
    # Brackets and separators the removed IDs leave behind.
    for _ in range(3):
        text = re.sub(r"[（(\[【]\s*(?:[、,，;；/和及与]\s*)*[）)\]】]", "", text)
        text = re.sub(r"([（(])\s*[、,，;；]\s*", r"\1", text)
        text = re.sub(r"\s*[、,，;；]\s*([）)])", r"\1", text)
        text = re.sub(r"([、,，;；])\s*[、,，;；]+", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\s+([。，；、）)])", r"\1", text)
    return text.strip()


ANALYSIS_SECTIONS = ("business", "trends", "risks")
# Written only when they apply: a review of a base version, a peer comparison, a valuation.
OPTIONAL_SECTIONS = ("changes", "peers", "valuation", "summary", "focus")


def allowed_references(observations, sources, evidence_ids=()):
    return (
        {o["source_id"] for o in observations}
        | {s["id"] for s in sources}
        | set(evidence_ids)
    )


def claim_is_supported(claim, allowed):
    if not isinstance(claim, dict):
        return False
    text, refs = claim.get("text"), claim.get("sources")
    return (
        isinstance(text, str)
        and bool(text.strip())
        and isinstance(refs, list)
        and bool(refs)
        and all(isinstance(ref, str) and ref in allowed for ref in refs)
    )


def counter_of(claim, allowed):
    """The evidence against a disputed conclusion, as the claim carries it:
    ``{}`` when it has none, None when what it has cannot be shown."""
    if "counter" not in claim:
        return {}
    counter = claim["counter"]
    if not claim_is_supported(counter, allowed):
        return None
    return {"counter": {"text": counter["text"].strip(), "sources": list(dict.fromkeys(counter["sources"]))}}


def filter_analysis(analysis, allowed):
    """Keep only claims whose every reference exists; count what was dropped."""
    kept, dropped = {}, 0
    for section in ANALYSIS_SECTIONS + OPTIONAL_SECTIONS:
        claims = analysis.get(section) if isinstance(analysis, dict) else None
        if section in OPTIONAL_SECTIONS and claims is None:
            continue
        if not isinstance(claims, list):
            kept[section] = []
            continue
        good = [
            {"text": c["text"].strip(), "sources": list(dict.fromkeys(c["sources"])), **({"view": True} if c.get("view") is True else {}),
             **({"calc": c["calc"]} if c.get("calc") else {}), **counter_of(c, allowed)}
            for c in claims[:100]
            if claim_is_supported(c, allowed) and counter_of(c, allowed) is not None
        ]
        dropped += len(claims) - len(good)
        kept[section] = good
    return kept, dropped


def validate_analysis(analysis, observations, sources, evidence_ids=()):
    """Check reference integrity; textual support still needs a research review."""
    allowed = allowed_references(observations, sources, evidence_ids)
    errors = []
    if not isinstance(analysis, dict):
        return ["invalid_analysis_shape"]
    for section in ANALYSIS_SECTIONS + OPTIONAL_SECTIONS:
        claims = analysis.get(section, [])
        if not isinstance(claims, list) or len(claims) > 100:
            errors.append("invalid_analysis_section:" + section)
            continue
        for claim in claims:
            if (
                not isinstance(claim, dict)
                or not isinstance(claim.get("text"), str)
                or not claim["text"].strip()
            ):
                errors.append("invalid_analysis_claim:" + section)
                continue
            refs = claim.get("sources")
            if (
                not isinstance(refs, list)
                or not refs
                or not all(isinstance(ref, str) and ref in allowed for ref in refs)
                or counter_of(claim, allowed) is None
            ):
                errors.append("missing_evidence:" + section)
    return errors


FINANCIAL_GAP = "Financial company: operating cash flow, free cash flow and cash conversion do not measure a bank's cash generation"


FOREIGN_GAP = "Foreign private issuer: annual analysis only (no 10-Q quarters; interim 6-K reports are not read as quarters)"
FOREIGN_VALUATION = (
    "foreign private issuer: the quote is per ADS and the share count per ordinary share, "
    "and no reliable ADS ratio or exchange rate is on file, so no multiple is computed"
)
FOREIGN_FORMS = ("20-F", "20-F/A", "40-F", "40-F/A")


def filer_kind(submissions):
    """'foreign' when the issuer files 20-F/40-F annual reports and never a 10-K."""
    recent = (submissions.get("filings") or {}).get("recent") or {}
    forms = set(recent.get("form") or [])
    if forms & set(FOREIGN_FORMS) and not forms & {"10-K", "10-K/A", "10-KT"}:
        return "foreign"
    return "domestic"


def industry_kind(sic):
    """Which set of measures applies, from the SIC code: 'bank' (deposit-taking
    institutions, 6000-6099), 'lender' (credit institutions, 6100-6199),
    'broker' (6200-6299), 'insurance' (6300-6411) or 'general'. A first sort
    only: the measures shown still depend on what the company discloses."""
    try:
        code = int(sic)
    except (TypeError, ValueError):
        return "general"
    if 6000 <= code <= 6099:
        return "bank"
    if 6100 <= code <= 6199:
        return "lender"
    if 6200 <= code <= 6299:
        return "broker"
    if 6300 <= code <= 6411:
        return "insurance"
    return "general"


def industry_from(sic, present=()):
    """The kind from the SIC code, corrected by what the company discloses: a
    holding company or a company under an unusual SIC that reports deposits
    and net interest income is measured as a bank, one that reports earned
    premiums and claims as an insurer, and a mortgage trust as a lender.
    ``present`` is the set of metric names found in its filings."""
    kind = industry_kind(sic)
    present = set(present or ())
    if kind == "general":
        if {"deposits", "net_interest_income"} <= present:
            return "bank"
        if {"premiums", "claims"} <= present:
            return "insurance"
        # A trust that holds loans and securities and not buildings lives off the
        # spread between their interest and its own; it reports no revenue.
        if str(sic) == "6798" and "net_interest_income" in present and "revenue" not in present:
            return "lender"
    return kind


def research_industry(root):
    """The kind of one research folder (snapshot SIC plus its observations)."""
    import json as _json

    def load(name, default):
        path = root / name
        try:
            return _json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default
        except (OSError, ValueError):
            return default

    snapshot = load("snapshot.json", {}) or {}
    observations = load("observations.json", []) or []
    return industry_from(snapshot.get("sic"), {o.get("metric") for o in observations if isinstance(o, dict)})


# Line items and measures shown for each kind besides the common ones. A
# measure whose inputs the company does not tag is left out, not guessed.
INDUSTRY_METRICS = {
    "bank": ("net_interest_income", "noninterest_income", "noninterest_expense", "provision", "deposits", "loans"),
    "lender": ("net_interest_income", "noninterest_income", "noninterest_expense", "provision", "loans"),
    "broker": ("net_interest_income", "noninterest_income", "noninterest_expense"),
    "insurance": ("premiums", "claims"),
    "general": (),
}
INDUSTRY_MEASURES = {
    "bank": ("net_revenue", "efficiency_ratio", "loan_to_deposit", "provision_ratio", "roe", "roa"),
    "lender": ("net_revenue", "efficiency_ratio", "provision_ratio", "roe", "roa"),
    "broker": ("net_revenue", "efficiency_ratio", "roe", "roa"),
    "insurance": ("loss_ratio", "roe", "roa"),
    "general": (),
}
INDUSTRY_LABELS = {"bank": "银行", "lender": "贷款机构", "broker": "券商", "insurance": "保险公司", "general": "一般企业"}
# What a kind does not measure: not written, not a gap, not on the checklist.
INDUSTRY_NOT_APPLICABLE = {
    "bank": ("gross_profit", "gross_margin", "operating_margin", "ebitda", "cost_of_revenue", "operating_cashflow", "capex", "free_cashflow", "cash_conversion", "fcf_yield", "debt_total", "net_debt"),
    "lender": ("gross_profit", "gross_margin", "operating_margin", "ebitda", "cost_of_revenue", "operating_cashflow", "capex", "free_cashflow", "cash_conversion", "fcf_yield", "debt_total", "net_debt"),
    "broker": ("gross_profit", "gross_margin", "operating_margin", "ebitda", "cost_of_revenue", "capex", "free_cashflow", "cash_conversion", "fcf_yield", "debt_total", "net_debt"),
    "insurance": ("gross_profit", "gross_margin", "ebitda", "cost_of_revenue", "capex", "net_debt"),
    "general": (),
}


CURRENCY_NAMES = {
    "USD": "美元", "TWD": "新台币", "CAD": "加元", "EUR": "欧元", "JPY": "日元", "CNY": "人民币",
    "HKD": "港元", "GBP": "英镑", "CHF": "瑞士法郎", "KRW": "韩元", "INR": "印度卢比", "AUD": "澳元",
    "BRL": "巴西雷亚尔", "DKK": "丹麦克朗", "SEK": "瑞典克朗", "NOK": "挪威克朗", "MXN": "墨西哥比索",
    "ILS": "以色列谢克尔", "SGD": "新加坡元", "ZAR": "南非兰特",
}

#: The reporting currency of the research being rendered (briefs, report,
#: workbook): set once by the step that renders, read by the formatters.
CURRENCY = contextvars.ContextVar("research_currency", default="USD")


def money_unit(code: str | None = None) -> str:
    """亿美元, 亿新台币, …: the amount unit the briefs and reports write."""
    return "亿" + currency_name(code or CURRENCY.get())


def hundred_millions(value, digits: int = 2) -> str:
    """An amount in 亿, a half rounded up as on paper: 5.005 is 5.01, where
    binary fractions print 5.00."""
    return f"{(Decimal(repr(value)) / 10**8).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP):,f}"


def currency_name(code: str | None) -> str:
    """The reporting currency as the reports write it: 美元, 新台币, … or its code."""
    return CURRENCY_NAMES.get(code or "USD", code or "USD")


def research_currency(root) -> str:
    """A research folder's reporting currency (its observations' unit)."""
    import json as _json

    try:
        observations = _json.loads((root / "observations.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "USD"
    return next((o.get("unit") for o in observations if isinstance(o, dict) and o.get("unit")), "USD")


def is_financial(sic):
    """Banks, lenders and brokers (SIC 6000-6299), whose cash flow metrics mislead."""
    try:
        return 6000 <= int(sic) <= 6299
    except (TypeError, ValueError):
        return False


VALUATION_GAP = "Historical market data and valuation vintage not verified; omitted"


def peer_reference_ids(table):
    """Citable IDs a peer table adds: its source facts and filings."""
    refs = set()
    for company in (table or {}).get("companies", []):
        for ids in (company.get("sources") or {}).values():
            refs.update(ids)
        refs.update((company.get("filings") or {}).keys())
    return refs


def valuation_reference_ids(valuation):
    """Citable IDs a valuation adds: price IDs and multiple row IDs."""
    refs = set()
    for row in (valuation or {}).get("rows", []):
        refs.add(row["id"])
        refs.update(row.get("sources") or [])
    for price in (valuation or {}).get("prices", []):
        refs.add(price["id"])
    return refs


def fold_delivery(checks, *, workbook=None, analysis=None, quarters=None, peers=None, valuation=None, snapshot=None):
    """Add quarterly coverage, workbook recalculation and narrative status to bundle checks."""
    foreign = bool(snapshot and snapshot.get("filer") == "foreign")
    if foreign:
        # Researched from its annual reports; quarters do not apply.
        checks["gaps"] = [g for g in checks["gaps"] if not g.startswith(("Fewer than", "Only "))]
        checks["gaps"].append(FOREIGN_GAP)
        quarters = None
    for accession in (snapshot or {}).get("skipped_documents") or []:
        checks["gaps"].append(f"Filing document too large to read: {accession}")
    if unread := (snapshot or {}).get("unread_filings"):
        checks["gaps"].append("Filing sections not read: " + ", ".join(unread))
    if snapshot and is_financial(snapshot.get("sic")):
        checks["gaps"].append(FINANCIAL_GAP)
    if valuation and valuation.get("rows"):
        checks["gaps"] = [g for g in checks["gaps"] if g != VALUATION_GAP]
    elif valuation and valuation.get("reason"):
        checks["gaps"] = [
            ("Valuation unavailable: " + valuation["reason"]) if g == VALUATION_GAP else g
            for g in checks["gaps"]
        ]
    if peers:
        checks["gaps"].extend(peers.get("gaps") or [])
    if quarters is not None:
        found = len(quarters.get("quarters", []))
        start = (quarters.get("window") or {}).get("start")
        if start is None and found < DEFAULT_QUARTERS:
            checks["gaps"].append(f"Only {found} fiscal quarters available before the cutoff")
        elif start is not None and (
            not found
            or _days(start, quarters["quarters"][0]["start"]) > 120
        ):
            first = quarters["quarters"][0]["start"] if found else "none"
            checks["gaps"].append(f"Quarterly data starts after the research start: {first}")
        if quarters.get("gaps"):
            checks["gaps"].append(
                "Quarterly values unavailable: " + ", ".join(quarters["gaps"][:12])
                + (" …" if len(quarters["gaps"]) > 12 else "")
            )
    if workbook is not None:
        if workbook.get("recalc") == "errors_found":
            checks["errors"].append("workbook_formula_errors")
        elif workbook.get("recalc") != "success":
            checks["gaps"].append("Workbook recalculation not verified")
    if analysis is None:
        checks["gaps"].append("Narrative analysis not supplied")
    elif isinstance(analysis, dict):
        if analysis.get("dropped"):
            checks["gaps"].append(
                f"{analysis['dropped']} analysis claims removed: references not found"
            )
        for section in analysis.get("missing_sections") or []:
            checks["gaps"].append("Analysis section unavailable:" + section)
    if snapshot and is_financial(snapshot.get("sic")):
        # A bank reports no capital expenditure line; the financial note
        # already says its cash flow figures do not apply.
        kept = []
        for gap in checks["gaps"]:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}:capex", gap):
                continue
            if gap.startswith("Quarterly values unavailable: "):
                items = [i for i in gap.split(": ", 1)[1].rstrip(" …").split(", ") if not i.endswith(":capex")]
                if not items:
                    continue
                gap = "Quarterly values unavailable: " + ", ".join(items)
            kept.append(gap)
        checks["gaps"] = kept
    if checks["errors"]:
        checks["state"] = "invalid"
    return checks


DURATION_METRICS = ("revenue", "net_income", "operating_cashflow", "capex")
INSTANT_METRICS = ("assets", "liabilities", "equity")


def _eligible_filings(filings, end):
    eligible = {}
    for filing in filings:
        accepted = filing.get("acceptanceDateTime")
        if not accepted:
            continue
        stamp = datetime.fromisoformat(accepted)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=ZoneInfo("America/New_York"))
        if stamp <= end and filing.get("form") in ("10-K", "10-K/A", "10-Q", "10-Q/A"):
            eligible[filing["accessionNumber"]] = filing
    return eligible


def _days(start, end):
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def _fact_versions(companyfacts, eligible, end):
    """(metric, start, end) -> list of fact versions from eligible filings, oldest first."""
    versions = {}
    companyfacts = with_own_share(companyfacts)
    contracts_only = _contracts_only(companyfacts, "us-gaap", "USD", eligible)
    for metric, tags in _SELECT_TAGS.items():
        for rank, tag in enumerate(tags):
            records = (
                companyfacts.get("facts", {})
                .get("us-gaap", {})
                .get(tag, {})
                .get("units", {})
                .get("USD", [])
            )
            for fact in records:
                filing = eligible.get(fact.get("accn"))
                value = fact.get("val")
                if (
                    not filing
                    or fact.get("end", "") > end.date().isoformat()
                    or isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    or (tag in CONTRACT_REVENUE and (fact["accn"], fact.get("start"), fact["end"]) in contracts_only)
                ):
                    continue
                key = (metric, fact.get("start"), fact["end"])
                versions.setdefault(key, []).append(
                    {
                        "value": value,
                        "tag": fact.get("tag", tag),
                        "rank": rank,
                        "accession": fact["accn"],
                        "form": filing["form"],
                        "published_at": filing["acceptanceDateTime"],
                        "source_id": fact["accn"] + ":" + fact.get("tag", tag) + ":" + fact["end"],
                        **({"derived": fact["derived"]} if fact.get("derived") else {}),
                    }
                )
    for key in [k for k in versions if k[0] == "_lse"]:
        totals = versions.pop(key)
        target = ("liabilities", key[1], key[2])
        if target in versions:
            continue
        equity = {v["accession"]: v for v in versions.get(("equity", key[1], key[2]), [])}
        derived = [
            {**v, "value": v["value"] - equity[v["accession"]]["value"], "derived": f"{v['tag']} − equity"}
            for v in totals
            if v["accession"] in equity
        ]
        if derived:
            versions[target] = derived
    for items in versions.values():
        items.sort(key=lambda v: (v["published_at"], -v["rank"]))
    return versions


def _part(fact, start, end):
    return {
        "source_id": fact["source_id"],
        "value": fact["value"],
        "start": start,
        "end": end,
        "accession": fact["accession"],
        **({"derived": fact["derived"]} if fact.get("derived") else {}),
    }


def quarterly_series(companyfacts, filings, end, count=DEFAULT_QUARTERS, start=None, extra=()):
    """The last ``count`` fiscal quarters, each value reported or derived.

    With a research ``start`` it is instead every quarter whose end falls
    between the start and the cutoff (at most ``MAX_QUARTERS``); earlier
    filings still serve as the year-to-date base a quarter is derived from.

    A 10-Q reports income-statement items for the quarter, but cash-flow items
    only year-to-date, and no filing reports a fourth quarter on its own. A
    quarter is therefore taken as reported when a 60-120 day fact exists, and
    otherwise derived as year-to-date minus the previous year-to-date with the
    same fiscal-year start (Q4 = annual minus nine months). Only filings
    accepted before the cutoff are used; when a later eligible filing restates
    a value, the latest is kept and the change is listed under revisions.
    ``extra`` names more income-statement metrics to carry; one a company does
    not report is left out rather than listed as a gap.
    """
    range_start = None if start is None else str(start)
    eligible = _eligible_filings(filings, end)
    versions = _fact_versions(companyfacts, eligible, end)
    latest = {key: items[-1] for key, items in versions.items()}
    revisions = []
    for (metric, start, period_end), items in versions.items():
        # A revision is a later figure for the same line: debt with and without
        # its current portion are two lines of one filing, not two versions.
        items = [item for item in items if item["tag"] == items[-1]["tag"]]
        distinct = {item["value"] for item in items}
        if len(distinct) > 1:
            revisions.append(
                {
                    "metric": metric,
                    "start": start,
                    "end": period_end,
                    "from": items[0]["value"],
                    "to": items[-1]["value"],
                    "from_source": items[0]["source_id"],
                    "to_source": items[-1]["source_id"],
                }
            )

    # Quarter windows: every discrete 60-120 day duration, and every step
    # between consecutive cumulative periods that share a fiscal-year start.
    windows = {}
    cumulative = {}
    for (metric, start, period_end) in latest:
        if metric not in DURATION_METRICS or not start:
            continue
        days = _days(start, period_end)
        if 60 <= days <= 120:
            windows[(start, period_end)] = start
        if 60 <= days <= 380:
            cumulative.setdefault(start, set()).add(period_end)
    for fy_start, ends in cumulative.items():
        ordered = sorted(ends)
        previous = None
        for period_end in ordered:
            days = _days(fy_start, period_end)
            if previous is None and 60 <= days <= 120:
                windows.setdefault((fy_start, period_end), fy_start)
            elif previous is not None and 60 <= _days(previous, period_end) <= 120:
                # Window starts the day after the previous cumulative end.
                step_start = (date.fromisoformat(previous) + timedelta(days=1)).isoformat()
                windows.setdefault((step_start, period_end), fy_start)
            previous = period_end
    # One window per quarter end: prefer the one with an explicit fiscal start.
    by_end = {}
    for (start, period_end), fy_start in sorted(windows.items()):
        by_end.setdefault(period_end, (start, fy_start))
    if range_start is None:
        ends = sorted(by_end)[-count:]
    else:
        ends = [e for e in sorted(by_end) if e >= range_start][-MAX_QUARTERS:]

    # The years the annual reports state. Some companies also report trailing
    # twelve months every quarter, whose starts are no fiscal year's.
    years = {
        period_end: start
        for (metric, start, period_end), items in versions.items()
        if start and 340 <= _days(start, period_end) <= 380 and any(v["form"].startswith("10-K") for v in items)
    }

    def fiscal_start_for(period_end, start):
        if period_end in years:
            return years[period_end]
        before = max((e for e in years if e < period_end), default=None)
        if before and _days(before, period_end) <= 300:
            opened = date.fromisoformat(before) + timedelta(days=1)
            near = [s for s, cum_ends in cumulative.items() if period_end in cum_ends and abs((date.fromisoformat(s) - opened).days) <= 7]
            return min(near) if near else opened.isoformat()
        best = None
        for fy_start, cum_ends in cumulative.items():
            if period_end in cum_ends and fy_start <= start and _days(fy_start, period_end) <= 380:
                # The earliest start that still spans at most a year is the
                # fiscal year's; a later one is just this quarter itself.
                if best is None or fy_start < best:
                    best = fy_start
        return best or start

    quarters, gaps = [], []
    for period_end in ends:
        start, _ = by_end[period_end]
        fy_start = fiscal_start_for(period_end, start)
        number = max(1, min(4, round(_days(fy_start, period_end) / 91.3)))
        values = {}
        for metric in (*DURATION_METRICS, *extra):
            direct = next(
                (
                    latest[(metric, s, period_end)]
                    for s in sorted({k[1] for k in latest if k[0] == metric and k[2] == period_end and k[1]})
                    if 60 <= _days(s, period_end) <= 120
                ),
                None,
            )
            if direct:
                values[metric] = {
                    "value": direct["value"],
                    "basis": "reported",
                    "sources": [direct["source_id"]],
                    "accession": direct["accession"],
                    "parts": [_part(direct, start, period_end)],
                }
                continue
            ytd = latest.get((metric, fy_start, period_end))
            prior_end = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
            prior = latest.get((metric, fy_start, prior_end))
            if ytd and prior and fy_start < start:
                values[metric] = {
                    "value": ytd["value"] - prior["value"],
                    "basis": "derived",
                    "sources": [ytd["source_id"], prior["source_id"]],
                    "accession": ytd["accession"],
                    "parts": [
                        _part(ytd, fy_start, period_end),
                        _part(prior, fy_start, prior_end),
                    ],
                }
            elif metric not in extra:
                gaps.append(f"{period_end}:{metric}")
        for metric in INSTANT_METRICS:
            fact = latest.get((metric, None, period_end))
            if fact:
                values[metric] = {
                    "value": fact["value"],
                    "basis": "reported",
                    "sources": [fact["source_id"]],
                    "accession": fact["accession"],
                    "parts": [_part(fact, None, period_end)],
                }
            else:
                gaps.append(f"{period_end}:{metric}")
        quarters.append(
            {
                "start": start,
                "end": period_end,
                "fiscal_year_start": fy_start,
                "label": f"FY{fiscal_year(period_end, fy_start)} Q{number}",
                "values": values,
            }
        )
    shown = {q["end"] for q in quarters}
    revisions = [r for r in revisions if r["end"] in shown]
    tags = {}
    for (metric, _start, period_end), item in latest.items():
        if period_end in shown and metric == "revenue":
            tags.setdefault(item["tag"], []).append(period_end)
    notes = []
    if len(tags) > 1:
        notes.append(
            "Revenue tag changes across quarters: "
            + "; ".join(f"{tag} ({min(ends_)}–{max(ends_)})" for tag, ends_ in sorted(tags.items()))
        )
    result = {"quarters": quarters, "revisions": revisions, "gaps": gaps, "notes": notes}
    if range_start is not None:
        result["window"] = {"start": range_start, "end": end.date().isoformat()}
    return result


def quarter_source_ids(series):
    return {
        source
        for quarter in (series or {}).get("quarters", [])
        for value in quarter["values"].values()
        for source in value["sources"]
    }


VERDICTS = ("support", "weaken", "mixed", "insufficient")


def _refs(value, allowed):
    return isinstance(value, list) and all(isinstance(r, str) and r in allowed for r in value)


def filter_judgments(candidates, reviews, allowed, base_judgments=()):
    """Core-judgment candidates and reviews of base judgments, citation-checked.

    Returns (items, dropped). Candidates get ids J<n> numbered after the base
    judgments, reviews R1.. in order;
    a review names the base judgment it reviews by ``base_id``.
    """
    items, dropped = [], 0
    # New ids continue after the base set so a confirmed set never repeats one.
    taken = [int(j["id"][1:]) for j in base_judgments or [] if str(j.get("id", ""))[1:].isdigit()]
    offset = max(taken, default=0)
    for candidate in (candidates or [])[:8]:
        statement = candidate.get("statement") if isinstance(candidate, dict) else None
        sources = candidate.get("sources") if isinstance(candidate, dict) else None
        if isinstance(statement, str) and statement.strip() and sources and _refs(sources, allowed) and counter_of(candidate, allowed) is not None:
            items.append(
                {
                    "id": f"J{offset + len([i for i in items if i['kind'] == 'new']) + 1}",
                    "kind": "new",
                    "statement": statement.strip(),
                    "sources": list(dict.fromkeys(sources)),
                    **({"calc": candidate["calc"]} if candidate.get("calc") else {}),
                    **counter_of(candidate, allowed),
                }
            )
        else:
            dropped += 1
    known = {j["id"]: j for j in base_judgments or []}
    for review in (reviews or [])[:12]:
        if not isinstance(review, dict) or review.get("base_id") not in known:
            dropped += 1
            continue
        verdict, sources = review.get("verdict"), review.get("sources") or []
        if verdict not in VERDICTS or not _refs(sources, allowed) or (verdict != "insufficient" and not sources):
            dropped += 1
            continue
        base = known[review["base_id"]]
        proposed = review.get("proposed_statement")
        items.append(
            {
                "id": f"R{len([i for i in items if i['kind'] == 'review']) + 1}",
                "kind": "review",
                "base_id": base["id"],
                "statement": base["statement"],
                "verdict": verdict,
                "reason": str(review.get("reason") or "")[:2000],
                # Only a weakened or mixed judgment gets new wording; a supported one stays as it was.
                "proposed_statement": proposed.strip()
                if verdict in ("weaken", "mixed") and isinstance(proposed, str) and proposed.strip()
                else base["statement"],
                "sources": list(dict.fromkeys(sources)),
                **({"calc": review["calc"]} if review.get("calc") else {}),
            }
        )
    return items, dropped


def confirmed_judgments(items, decisions, base_judgments=()):
    """The formal judgment set a version carries once the user has decided.

    A new candidate becomes a judgment when adopted. A review keeps its base
    judgment: adopted, the suggestion's wording and evidence replace it;
    rejected, the old wording and evidence stay. A base judgment no review
    reached carries over unchanged, including placeholders without new evidence.
    """
    base = {j["id"]: j for j in base_judgments or [] if isinstance(j, dict) and j.get("id")}
    reviewed = {item["base_id"] for item in items if item["kind"] == "review"}
    confirmed = [
        {"id": j["id"], "statement": j["statement"], "sources": list(j.get("sources") or [])}
        for key, j in base.items()
        if key not in reviewed
    ]
    for item in items:
        decision = decisions.get(item["id"])
        if item["kind"] == "new" and decision == "adopted":
            confirmed.append({"id": item["id"], "statement": item["statement"], "sources": item["sources"]})
        elif item["kind"] == "review" and (decision in ("adopted", "rejected") or not item.get("sources")):
            previous = base.get(item["base_id"]) or {}
            # A weakened or mixed verdict without new wording records the
            # verdict only: the old judgment keeps its own wording and evidence,
            # never the evidence that weakens it.
            reworded = item["verdict"] == "support" or item.get("proposed_statement") != item.get("statement")
            adopted = decision == "adopted" and item["verdict"] != "insufficient" and bool(item.get("sources")) and reworded
            confirmed.append(
                {
                    "id": item["base_id"],
                    "statement": item["proposed_statement"] if adopted else item["statement"],
                    "sources": item["sources"] if adopted else list(previous.get("sources") or []),
                    "verdict": item["verdict"],
                }
            )
    return confirmed
