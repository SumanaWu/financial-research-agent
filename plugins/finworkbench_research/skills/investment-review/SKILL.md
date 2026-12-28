---
name: investment-review
description: "Whether to buy, add to, hold, trim or sell one US stock, argued from both sides and checked, and how the decision becomes an order in the simulated account when there is one. Triggers on should I buy X, should I sell X, is it time to add, 要不要买, 该不该卖, 加仓还是减仓."
---

# Investment review

1. **Run the workflow** `investment-review` with `symbol`, and with `question` in the user's own words when an event, a price or a view prompted it, and `horizon` and `holds` when they said so. It collects the figures, judges and has every sentence checked. Do not collect the same data before it.
   How it judges is the user's choice, in `mode`:

   | `mode` | What happens | For |
   |---|---|---|
   | `quick` | One analyst looks and judges | A first view; the least time and money |
   | `debate` | Two analysts, two sides argue, someone who argued neither rules | A decision with money behind it |
   | `both` | One judge and the debate, on the same evidence, neither seeing the other | Seeing whether the answer holds however it is reached; costs little more than `debate` |

   Take the mode from what they said ("quickly", "argue it out", "compare the two"). When they did not say, ask once with `AskUserQuestion`, these three as the options; without that tool, or in a scheduled run, use `debate`.
   Several stocks: screen first with one script (`tools.sec_data`, `tools.market_checks`), then review the one or two that matter.
2. **Report** the decision, its strongest objection, what would show it wrong and when to look again, in that order, with the file the workflow wrote. That file is the deliverable: build no second report or charts around it unless asked. With `both`, put the two `views` side by side in a small table (decision, main reason, strongest objection), whether or not they agree. When `decision` is null they disagreed: say which point they part on and leave the choice to the user. Do not pick, average or vote, and place no order. "Do nothing" is a result: do not soften it and do not look for a different answer.
3. **Orders only in the simulated account, and only when the user asked for it** or this is the account's own run. With `SimAccount` and `SimOrder` in your tools:
   - `SimAccount` first: the room each limit leaves decides the size, not the strength of the argument. `account_room_usd` is the most the limits allow, not a target; a first position is usually a third to a half of it.
   - Copy reason, objection, `wrong_if` and `review_on` from the review into `SimOrder`. A decision not to trade goes to `SimAccount` with `action="record"`, so that it is judged later too.
   - An order the limits refuse is sized again once, or left. Never split it to get around them.
   Real brokerages follow their own approval; this skill never places an order there on its own.
