---
name: why-moving
description: "Why a stock, sector or the market moved: what is its own and what is the market's, the dated cause with who stands behind it, and what followed such moves before. Says so when no reliable cause is found. Triggers on why is X down, why did X jump, what happened to X today, 为什么跌, 异动."
---

# Why it moved

People want one cause. Often there are two, or none anyone can show. Say which.

1. **Measure the move first.** `get_quotes` from `tools.market_checks` for the stock, `SPY` and its sector ETF or two close peers. Move of its own = the stock's less the sector's. If that is under about a third of the whole, the story is the sector or the market: explain that instead. Check the date; a holiday or a stale print is not a move.
2. **Find what came just before it.** `get_company_events` from `tools.sec_data` since five days before, then `verify_news` with the most likely cause in one sentence. Look also for an ex-dividend date, a split, index changes, and news of a large customer, supplier or rival. Intraday bars settle the order: a report published after the move did not start it.
3. **Weigh each candidate** by three things: it came before the move; an official or issuer page, or two publishers, carry it; its size could produce this move. One that misses the first is out. One that misses another is "possible".
4. **Look at what followed before.** `event_study` with a move of this size. Give the median, the share that beat SPY and the number of cases. Under ten cases, say it is too few to lean on.

Answer in this order: the move and how much of it is the stock's own; the cause, its time and its source, or "no reliable cause found" with what was looked at; what the market may be reading into it, marked as a reading; what followed such moves before; the next date that can settle it. About 150 words, in the reply: no report or chart file unless asked. Give no buy or sell call unless asked, and then go through `investment-review`.
