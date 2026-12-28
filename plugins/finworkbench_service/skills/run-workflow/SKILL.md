---
name: run-workflow
description: Orchestrate parallel subagent pipelines from a JavaScript workflow script. Fan out work across many items (tickers, filings, findings) then synthesize, or run a saved workflow by name. Read before writing a script; unlocks SaveWorkflow.
---

# Programmatic Workflows (RunWorkflow)

Use `RunWorkflow` when a deterministic pipeline should orchestrate multiple subagents — fan-out research then synthesize, classify then act per item, generate then verify. Prefer it over issuing many `Task` calls yourself when the dispatches are data-driven (one per ticker, per filing, per finding). Do NOT use it for a single subagent (use `Task`) or for code that dispatches nothing (use `ExecuteCode`).

## The script

You write JavaScript (ES2020). It executes server-side: the script itself cannot touch the workspace filesystem — the subagents it dispatches can. The script must declare a pure object literal first:

```js
export const meta = { name: 'ticker-briefs', description: 'Fan out research, synthesize' }
```

`name` (letters, digits, `-`, `_`) and `description` are required; no variables or function calls inside the literal. The rest of the body is free-form async JS — top-level `await` and `return` both work, and the `return` value (JSON-serializable) becomes the run result. Return a synthesis rather than the raw children: a large result is clipped for display, and a clipped object is unparseable.

## Built-ins

- `await agent(prompt, opts?)` — dispatch one subagent, resolve to its result text. The child starts blank: it sees nothing of this conversation, of the script, or of its sibling children, so the prompt must carry everything it needs — and its final text is the whole of what comes back. `opts`: `agentType` (default `'general-purpose'`; same types as `Task`), `label` (display name), `phase` (progress group), `schema` (JSON Schema — the child answers as matching JSON and the resolved value is the **parsed object**, or `null` if it cannot).
- `await pipeline(items, ...stages)` — **the default for multi-stage work.** Each item flows through every stage independently, with NO barrier between stages: item A can be in stage 3 while item B is still in stage 1, so the run costs the slowest single chain rather than the sum of each stage's slowest item. Each stage receives `(prevResult, originalItem, index)`; a throwing stage nulls that item and skips its remaining stages.
- `await parallel(thunks)` — run an array of `() => Promise` thunks concurrently, resolving to results in order; already-started promises (`parallel([agent(...), ...])`) work too. Use it for a single fan-out, or where the next step genuinely needs the whole set at once — dedup across all results, an early exit when the count is zero, one child weighing the others. Needing to `map`/`filter` between stages is not such a case: do that inside a pipeline stage.
- `phase(title)` / `log(message)` — progress markers streamed live to the user.
- `args` — the `params` value passed to `RunWorkflow`, verbatim.

Failure semantics:

- A failed slot resolves to **`null`** — the child errored, timed out, or the run had already spent its dispatch cap. Read `null` as "no result from this call", never as "the child ran and found nothing": a run whose children all return `null` has produced nothing, so check before reporting success and write the synthesis to survive partial results.
- A call your script got wrong — unknown `agentType`, an oversized prompt or schema — is a bug rather than a failure, and so is an ordinary typo or a wrong shape handed to a helper. Those end the run with the real error, in a `parallel` slot or a `pipeline` stage too, instead of leaving you a silent list of nulls to explain.

Limits (defaults): 64 dispatches per run, 8 running at once — extra `agent()` calls queue, so fan out freely — and 30 minutes per child.

## Examples

Single fan-out — one dispatch per item, synthesized in JS:

```js
export const meta = { name: 'ticker-briefs', description: 'Research each ticker, then synthesize' }

phase('Research')
const briefSchema = {
  type: 'object',
  properties: { summary: { type: 'string' }, risks: { type: 'array', items: { type: 'string' } } },
  required: ['summary'],
}
const results = await parallel(args.tickers.map((t) => () =>
  agent(`Research ${t}: fundamentals, recent news, key risks.`, { agentType: 'research', label: t, schema: briefSchema })))

phase('Synthesize')
const briefs = {}
const failed = []
results.forEach((r, i) => { if (r !== null) briefs[args.tickers[i]] = r; else failed.push(args.tickers[i]) })
log(`${Object.keys(briefs).length} briefs, ${failed.length} failed`)
return { briefs, failed }
```

Two stages per item, no barrier — a slow filing never holds up the others:

```js
export const meta = { name: 'filing-risk-sweep', description: 'Summarize each filing, then stress-test it' }

const reviewed = await pipeline(
  args.tickers,
  (ticker) => agent(`Summarize ${ticker}'s latest 10-Q: segment results, guidance changes, new risk language.`,
    { agentType: 'research', label: ticker, phase: 'Read' }),
  (summary, ticker) => summary === null ? null : agent(
    `Challenge this ${ticker} summary — what does it overstate, omit, or take on trust?\n\n${summary}`,
    { agentType: 'equity-analyst', label: `${ticker} review`, phase: 'Challenge' }),
)

log(`${reviewed.filter((r) => r !== null).length}/${args.tickers.length} reviewed`)
return Object.fromEntries(args.tickers.map((t, i) => [t, reviewed[i]]))
```

Set `phase` per dispatch rather than calling `phase()` inside a stage: items run concurrently, so a global marker set mid-pipeline reflects whichever item reached it last. Guard each stage on its input, and test against `null` rather than truthiness — `0`, `false` and `""` are answers a child succeeded with, and `summary && agent(...)` would drop them as failures.

## A team for a task no workflow covers

`RunWorkflow(workflow="team", params={"goal": "...", "steps": [...]})` runs your steps on the shared board, sends someone after what a step reports it cannot do without, and delivers sentences the program and a verifier checked. Use it when later steps depend on earlier ones or the figures must be checked; not for something one or two `Task` calls answer.

`goal` must be complete in itself (entities, period, purpose, language). Pass the 2 to 4 `steps` you would start with, in the form below; collecting and analysing only, since writing and checking are added. Without them a planner writes the steps first, one more model call. Optional: `"inputs"` (files, board ids), `"constraints"`, `"deliverable"`, `"budget"` (`small`, `standard`, `large`). Report its `answer` as given with `gaps` and `conflicts`; do not add figures of your own.

## investment-review: a decision on one stock

`RunWorkflow(workflow="investment-review", params={"symbol": "KO", "mode": "both", "question": "...", "horizon": "...", "holds": true})` collects the figures and checks every sentence of the conclusion. `"mode"` says who judges: `quick` one analyst, `debate` two sides and a third who rules, `both` the two side by side. Only `"symbol"` is required; `"holds"` left out is answered by the simulated account. It places no order. The skill `investment-review` says what to do with its result.

## Declared workflows

Most fixed procedures need no JavaScript: a list of steps, run in dependency order by the same engine, board and quality gate.

```json
{
  "purpose": "Compare the capital expenditure of several companies.",
  "use_when": "The user wants capex compared across companies.",
  "params": {"type": "object", "properties": {"tickers": {"type": "array", "items": {"type": "string"}}, "years": {"type": "string"}}, "required": ["tickers"]},
  "permissions": ["output.write"],
  "steps": [
    {"id": "data", "by": "data-prep", "goal": "Collect capital expenditure of {params.tickers} for {params.years}, from their filings, into capex/capex.csv"},
    {"id": "plans", "by": "research", "goal": "What each of {params.tickers} said it will spend next and why", "optional": true},
    {"id": "write", "by": "equity-analyst", "goal": "Compare level, growth and stated plans", "needs": ["data", "plans"], "deliverable": "claims", "gate": "verified"},
    {"id": "file", "by": "action:render_claims", "needs": ["write"], "goal": "Capital expenditure compared"}
  ]
}
```

- `by`: a sub-agent type, `action:<name>` (`evidence`, `lookup`, `check_claims`, `render_claims`, `board_read`, `board_post`) or `workflow:<name>` with its params in `with`.
- `deliverable`: `findings` (default; facts with sources, posted to the board), `claims` (sentences that cite board ids), `text`, or a JSON Schema. `gate: "verified"` has the claims checked by the program and an independent verifier; give it to the step the user will read, and do not swap it for a verifier step of your own. Figures calculated from the cited ones (ratios, changes, percentage points) pass it; comparisons are written as table cells.
- A step gets the results of its `needs` and nothing else. A failed step becomes a named gap for those after it.
- `permissions`: `evidence.read` (read a delivered company research named by the param `research`), `output.write` (write result files).

## Saving

`SaveWorkflow(name=..., plan={...})` checks and rehearses a workflow, then keeps it for every conversation, from the next turn on. Do it when the user asks to keep a procedure. After a `team` run, take the `plan` of its result, put `{params.<name>}` where this request's own names and dates were, declare them in `params`, and save that. `script=` saves JavaScript instead and `from_run=` a script that already ran here. Saved ones also live at `.agents/workflows/<name>.js`.

`RunWorkflow(..., dry_run=true)` rehearses without calling a model: dispatches, layers, permissions, and what happens when each step fails.

## Going on with a run

- **It failed or was stopped:** `RunWorkflow(resume_from="<run id>")`, with a corrected `script` if that was the cause. Steps whose inputs did not change are reused, not paid for again.
- **It ended with `status: "needs_input"`:** ask the user its `question`, then `RunWorkflow(resume_from="<run id>", answers={"<key>": "<their answer>"})`.
- **The user adds something while it runs:** `Task(action="update", task_id="<run id>", prompt=...)`. It is read at the workflow's next checkpoint; a workflow that reads none refuses, and you say so.

## More for scripts

- `await agentResult(prompt, opts)`: like `agent()`, but resolves to `{ok, value, reason, detail}`; `reason` is `timeout`, `invalid_schema`, `rate_limited`, `provider_error`, `suspended`, `cancelled`, `cap_reached`, `refused` or `error`.
- `await workflow(name, params)`: run another workflow as a step (one level deep; same caps and board).
- `await act(name, opts)`: a program action, as in declared steps.
- `await inbox()`: messages sent to the run since the last call, as `[{text, from}]`.
- `await askUser(question, {key, options})`: ends the run as `needs_input` unless the answer is already known.
- `gate.verified(unit)` and `plan.run(PLAN, args)`: the shared quality gate and step runner. A step of `plan.run` that reports what it lacks, or sources that disagree, gets a second step that looks for it before anything waiting starts (at most 2 a step, 6 a run).
- `await discuss.run({question, evidence, ids, sides: [{key, stance, by}, {key, stance, by}], judge, choices})`: two sides argue from the same evidence, answer each other once, and `judge`, who argued neither, rules. Returns `{ruling, agreed, open, needs}`. For a decision with a real case on both sides; at most five dispatches.
- `opts` also takes `closed: true` (no tools, only the prompt: cheaper and cacheable for writing and checking), `timeout` (seconds) and `fallback` (stand-in agent types). Put what several prompts share first and what differs last.

## Running

`RunWorkflow(script=..., params={...})` (or `script_path=...`, or `workflow="<name>"`) returns a task id immediately and runs in the background. You are notified when the run finishes. Each dispatched child is a real background task: drill into a truncated result with `TaskOutput(task_id="<child task_id>")`. Run artifacts (per-child records, `result.json`) land under `.agents/threads/<thread>/workflows/<run-id>/`.
