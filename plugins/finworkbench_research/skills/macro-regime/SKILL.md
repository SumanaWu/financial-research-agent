---
name: macro-regime
description: "Where the US economy and rates stand and which way they move, from dated FRED series, and what that has meant for a kind of company or portfolio. Triggers on macro environment, rate cycle, is a recession coming, how do rates affect X, 宏观环境, 加息降息影响."
---

# Macro regime

Read the series, not the commentary about them. One script with `tools.macro` gets them all; print the latest value, the value 3 and 12 months before, and each one's date.

| Question | Series |
|---|---|
| Growth | `GDPC1`, `PAYEMS`, `UNRATE`, `ICSA` |
| Inflation | `CPILFESL`, `PCEPILFE`, `T5YIFR` |
| Policy and rates | `DFEDTARU`, `DGS2`, `DGS10`, the curve from `get_treasury_rates` |
| Credit and stress | `BAMLH0A0HYM2`, `NFCI`, `VIXCLS` |

- Year-on-year for price indexes and payrolls, levels for rates and spreads. Name each date: some series are two months behind.
- These series are revised. For a judgment about a past day pass `as_of`.
- State each question as a level and a direction ("core PCE 2.8%, down from 3.2% a year ago"), then the regime in one sentence. When the four disagree, say which two and leave it at that; forcing one label is the usual mistake.
- For a company or portfolio, name the channel before the effect: floating debt due, demand that needs credit, input costs, the currency, the discount rate on distant profits. Check it in the company's own filing or figures. Without a channel there is no effect to claim.
- Say what would change the reading, and the date of the next release that could (`get_economic_calendar`).

No forecast of the next rate decision as fact; market pricing is a price. About 250 words and one table, in the reply: no report or chart file unless asked.
