---
name: portfolio-diagnosis
description: "Health check of the user's own portfolio against their investing profile: concentration, exposure by sector, region and asset class, cash, currency mix, and risk fit (volatility, beta, drawdown), with a stress test, ending in a few next steps. Triggers on diagnose my portfolio, portfolio review, risk review, stress test, am I too concentrated, how risky is my portfolio, 组合体检, 压力测试."
---

# Portfolio Diagnosis

A one-minute read of what the user holds, measured against what they told you they want. Every finding carries a number and what that number is compared with. No lecture and no trade calls.

## 1. Inputs

- `.agents/user/profile/portfolio.json`: the holdings. When this turn already read it, use that copy.
- The `## Investment Profile` block in your system prompt: its Risk level, Investor type, Experience, Markets, Wants to trade, Analysis approaches, Investing styles, Holding horizon and Sectors lines. A line may hold an older profile's free text: read what is there. When the block has no line for what you need, an older profile may keep it in a free-text key of `.agents/user/profile/preference.json`, such as `risk_tolerance` or `holding_period`. With no risk level at all, report the risk numbers without a fit verdict.
- A brokerage in `<mcp-servers>`: take positions and cash balances from it, unless this turn already fetched them. Its quantities and market values win over the file. If they differ from `portfolio.json`, say so in one line and offer to re-import. Don't write the file here.
- No holdings: say the diagnosis needs them and ask for a few positions as ticker and quantity.

## 2. Compute, in one `execute_code` call

```python
from tools.market_checks import portfolio_risk, get_quotes  # the risk figures; US prices
from tools.yf_price import get_multiple_stocks_history      # prices elsewhere, currency pairs ("HKDUSD=X"), crypto ("BTC-USD")
from tools.yf_fundamentals import get_company_info          # country, quoteType, category, currency
```

- **Value**: quantity times the latest price, or the broker's market value, all converted to the currency most of it is in. Cash counts toward the total.
- **Risk**: one `portfolio_risk(holdings=[{"symbol", "value"}], cash=...)`. It gives concentration, sectors, volatility, beta, past falls, each holding's share of the risk and what a falling market would do. Use its figures; do not write the formulas again. It compares with `SPY`: for a portfolio held mostly elsewhere say so beside the beta. Name what it lists in `not_measured`.
- **Exposure** it does not know:
  - Region: from the listing. No suffix is `us`, `.HK` is `hk`, `.SH`/`.SZ` is `cn`, `.T` is `jp`, European exchanges are `eu`. Note it when a holding lists in one market and does business mainly in another.
  - Asset class: from `instrument_type`; an ETF's sector is its `category`.
  - Compare each with the stated Markets, Wants to trade and Sectors: the weight outside them, and any stated one with nothing in it. Read Wants to trade against only the values `instrument_type` shares with it (`stock`, `etf`, `option`, `crypto`, `bond`, `fund`), and skip that comparison when none of those is stated.
- **Currency mix** when more than one currency is held.
- **A question about one shock** ("what if NVDA halves", "what if rates jump"): the holding's weight times the fall, plus the rest at its beta, and say it is arithmetic, not a forecast.

Print only the figures the findings need. Save them, with the as-of date and the gaps, to `portfolio-diagnosis/<YYYY-MM-DD>.json` in a task directory. When an earlier run is there, lead with what changed since.

## 3. Judge the fit

Rough bands, not rules:

| Risk level | Annualized volatility | Drawdown it can sit through |
|---|---|---|
| conservative | under 10% | about 10% |
| moderate | 10 to 15% | about 20% |
| growth | 15 to 22% | about 30% |
| aggressive | over 22% | 40% or more |

Read drawdown as the larger of `max_drawdown` and twice the volatility, since calm years understate a bad one.

Worth a finding: a holding whose `share_of_risk` is well above its weight; a position over about 20% (a broad index ETF aside); `equal_bets` under about 8; one sector over about 40%; more than about 10% outside the stated markets or asset classes; volatility or drawdown past the band; beta far from 1 without the profile asking for it; cash over about 20%. When Investing styles includes `income`, add the weighted dividend yield.

## 4. Write it

Pitch the wording to Investor type and Experience: figures without definitions for `professional` or `over_10y`, and each term explained once for `student` or `under_1y`.

- **Headline**: one sentence, the most important thing, with its number.
- **Findings**: three to five bullets, most important first. Each has a number and its comparison: the profile, the benchmark, or a band above. One finding may say what is fine, when it reassures.
- **Data**: one line with prices as of a date, the benchmark, and the base currency. Name what was left out and why: no price, an option with no broker value, under a year of history. Never fill a gap with a guess.
- **Next**: two or three follow-up tasks, offered and named concretely. For example: "Stress-test NVDA, 31% of the portfolio, against a 40% drawdown." Or: "Find lower-correlation names in Hong Kong to offset the tech weight." Fit them to the stated Investing styles, Analysis approaches and Holding horizon. Offer tasks, never trades. When the user picks one, handle it as a new request.

About 200 words, readable in a minute. At most one small table.
