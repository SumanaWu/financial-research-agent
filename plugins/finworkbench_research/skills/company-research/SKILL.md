---
name: company-research
description: Standardized US company research at a historical cutoff, with SEC evidence, deterministic financial calculations, HTML and Excel. Use for a company-research form request or explicit company-research workflow.
---

**New research or a requested rebuild:** call RunWorkflow with no params and `workflow: "company-research"`, or `workflow: "peer-comparison"` when the research scope lists `peers`. The server already holds the scope, the SEC identity and the output folder; the workflow collects, calculates, writes the analysis and seals the delivery by itself. Then end your turn right away and say the research is running in the background; do not claim results until the workflow reports back. Never wait for it with `sleep`, polling loops or repeated file checks: you are woken automatically when it finishes, and a sleep only holds the user's turn open after the work is done.

**When the workflow reports back:** read its result, then tell the user the delivery state (partial / blocked / invalid), the number of analysis claims, any errors and the gaps, and point to report.html and research.xlsx in the research folder. A finished chat is not proof of a valid report: the result card's check is authoritative.

**When the workflow fails:** tell the user the step and the error message it reported, say the run did not deliver, and stop. Do not do the workflow's work yourself: never run `company_research.cli collect` or `prepare`, never contact SEC yourself, never dispatch the analysts with Task, and never make up, guess or reuse an SEC identity (name or email) — only the server holds the user's identity. Also do not debug it: never write, edit, copy or probe a workflow script, never start a test or replacement workflow, and never relaunch it on your own. Never say a rerun is in progress unless you started it at the user's request and it is running. A failed run is fixed by the developers and rerun on request, not finished or repaired by you.

**During a research thread:** do not edit agent.md, memory files or anything outside the research folder, and do not re-verify the delivered files yourself; the server's check on the result card is the verification.

**Follow-up questions:** answer from the files already in the research folder (observations.json, metrics.json, evidence/, analysis.json, validation.json) with their source IDs. Do not relaunch the workflow for a question.

**Narrative correction the user asks for:** edit analysis.json (claims are `{text, sources}`; every source must be an observation source_id, a filing accession or an evidence paragraph ID), then run `python -m company_research.cli render --root ROOT` and `python -m company_research.cli seal --root ROOT`. Never rebuild or edit the workbook, raw/ or evidence/.

**Never:** run the collector or contact SEC outside the workflow, invent an SEC identity, change the scope (it is immutable; a different company or date needs a new research), use current financials, today's prices, web searches or your own valuation math to fill historical gaps, rewrite scope.json, trade or send notifications. Do not derive causal explanations or rule out working-capital effects from aggregate figures; missing tax, one-off, financing or working-capital detail stays a named uncertainty. Valuation comes only from the workflow's own valuation.json (closing prices on the research dates, split events undone, and the share counts the company reported); when prices were unavailable, valuation stays a named gap. A correct delivery is usually "partial".
