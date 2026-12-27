---
name: team-patterns
description: "How to split work between subagents and when not to: which pattern fits, how big to make each task, who talks to whom, how to settle a disagreement. Read it before dispatching three or more subagents, or when a team's results conflict."
---

# Team patterns

A team helps when parts are independent, need different tools, or must be checked by someone who did not write them. It hurts when each step builds on the last: every hand-off loses context. Leave such a chain to one subagent.

## Pick by the shape of the work

| The work | Pattern | First dispatch |
| --- | --- | --- |
| The same question about several companies or documents | Fan out, one task each, one shared list of fields and definitions | One per item, up to four; more items go in one script or a workflow |
| Numbers several members will use | One owner of the data | `data-prep` alone. The others start when it has posted, or at once when they have other work to do first |
| Data, then analysis, then a document | Hand-off by files | The data step, plus any research that does not need it |
| A decision with a real case on both sides | Two sides, one round | One task per side from the same files, then one that argued neither |
| A result somebody will act on | Write, check, fix | The writer, then `verifier` with the files it used |

Start with the fewest that can do it. Add one when a result shows a gap, not in advance.

## Write the task so nobody has to guess

- One owner for each file and each number. Name the path it writes.
- Entity, period, unit and definition ("GAAP operating income over net revenue"), and the as-of date.
- What is out of scope, and who has it.
- When members will need each other, dispatch them in one response and say in each prompt who prepares what. They see each other's ids and ask directly.
- `size`: `small` for one lookup or check, `standard` for a normal task, `large` only for many documents in one task.

Several companies in one table is one script that loops over them, not one subagent each.

## When results disagree

1. Same definition, period and unit? Most conflicts end here.
2. Go to the original: the filing over a data vendor, the company's own statement over a report of it.
3. Post the right figure on `TeamBoard` with `"rejects"` naming the wrong one. Everyone who used it is told.
4. Still open: report both with their sources. Do not take a vote; subagents on one model make the same mistake together.

Let the two sides of a decision answer each other once. A second round repeats the first.

## When it goes wrong

- A subagent that stopped at its budget has said what is left. Resume it for that part, or drop the part.
- The same failure twice means the approach is wrong. Change the source or the role; do not send it again.
- Two members doing the same lookup means nobody owned it. Name an owner and tell the other with `action="update"`.
