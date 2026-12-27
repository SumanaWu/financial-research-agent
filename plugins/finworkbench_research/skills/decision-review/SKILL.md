---
name: decision-review
description: "Judge past investment decisions once their review day has come: were they right, was it judgment or luck, and what to change. Triggers on review my decisions, how did that trade turn out, weekly review, 复盘, 当时的判断对不对."
---

# Decision review

1. `SimAccount` with `action="due"` lists what is due, with what the stock and SPY did since. Without a simulated account, take the decision, its date and its reasons from the user or from the thread it was made in, and get the same two returns with `event_study` from `tools.market_checks` (`event="dates"`).
2. For each, check `wrong_if` **before** looking at the return: did that happen? Read the filing or the figure it names.
3. Judge the decision and the outcome apart:

| | What it rested on held | It did not |
|---|---|---|
| Beat SPY | right, from judgment | right by luck: say so |
| Lagged SPY | unclear or wrong: was the objection the reason? | wrong, from judgment |

   A decision not to buy is judged the same way, against what the stock then did. One stock over a few weeks proves little; use "unclear" when nothing it rested on has been reported yet.
4. Write it back with `action="review"`: the verdict, whether it came from judgment or luck, and one lesson somebody could act on next time ("size by volatility when the event is a trial result"), not "be more careful".
5. With five or more reviewed, look for a pattern across them: one sector, one kind of reason, or objections that kept coming true.
