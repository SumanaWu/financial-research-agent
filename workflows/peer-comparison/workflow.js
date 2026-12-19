export const meta = { name: 'peer-comparison', description: 'SEC point-in-time research of one company against up to four peers: programs collect every company, build one comparison table and seal; evidence analysts write the narrative and the peer comparison in parallel' }

// Dispatch schemas are capped at five levels of nesting (schema_max_depth), so
// each claim is pinned by its required keys only; finalize checks every text
// and citation anyway and drops what does not hold up.
const CLAIMS = {
  type: 'object',
  properties: { claims: { type: 'array', maxItems: 12, items: { type: 'object', required: ['text', 'sources'] } } },
  required: ['claims'],
}
const JUDGMENTS = {
  type: 'object',
  properties: { judgments: { type: 'array', maxItems: 5, items: { type: 'object', required: ['statement', 'sources'] } } },
  required: ['judgments'],
}
const REVIEW = {
  type: 'object',
  properties: {
    verdict: { type: 'string', enum: ['support', 'weaken', 'mixed', 'insufficient'] },
    reason: { type: 'string', minLength: 1, maxLength: 800 },
    proposed_statement: { type: 'string', maxLength: 400 },
    sources: { type: 'array', maxItems: 6, items: { type: 'string', minLength: 1 } },
  },
  required: ['verdict', 'reason', 'sources'],
}

const SECTIONS = {
  business: {
    label: 'Business',
    ask: 'Describe what the company does: segments, products and services, customers, geography and business model, as stated in the latest annual filing. Read the "business" section first; use "mdna" for segment detail. 4-8 claims.',
  },
  trends: {
    label: 'Financial trends',
    ask: 'Explain the financial trends: multi-year revenue growth, margins, cash flow and capex, balance sheet, and the recent quarters in quarters.json. Base numbers on metrics.json, observations.json and quarters.json (cite their source IDs), and explanations on "mdna" paragraphs. Do not compute new numbers. 4-8 claims.',
  },
  risks: {
    label: 'Risks',
    ask: 'Summarize the most material risks disclosed in the "risk" section and any risk visible in the financial data (for example rising liabilities or falling cash conversion). 4-8 claims.',
  },
}

const CITE = 'Write in Simplified Chinese for an investor: plain sentences with the figures in words and numbers, never an ID, file name or JSON field name inside the text (IDs go only in sources). Cite only IDs that exist in the folder: paragraph IDs from evidence/*.json, source_ids from observations.json or quarters.json, accession numbers from sources.json, the source IDs listed in peers.json, or (for valuation) the row and price IDs in valuation.json.'

phase('Prepare data')
const collected = await research('collect')
// Peers: financial data only, all at once; a peer that fails is a gap in the table.
const peerCiks = collected.peers || []
const peerResults = await parallel(peerCiks.map((cik) => () =>
  research('collect_peer', { cik }).catch((e) => ({ cik, error: String(e && e.message || e) }))))
const peerErrors = peerResults.filter((r) => r && r.error)
if (peerErrors.length) log(`${peerErrors.length} peer(s) unavailable: ${peerErrors.map((r) => r.cik).join(', ')}`)
const prepared = await research('prepare')
const root = prepared.root
if (prepared.state === 'blocked') {
  const sealed = await research('finalize')
  return { status: 'blocked', collect: collected, prepare: prepared, finalize: sealed }
}

phase('Write analysis')
const context = `Research folder: ${root}. Company: ${prepared.company || 'see snapshot.json'}; as-of date ${prepared.as_of}.` +
  (prepared.start ? ` The user chose the research range ${prepared.start} to ${prepared.as_of}: cover the fiscal years and quarters in that range (metrics.json and quarters.json hold exactly them), not only the latest ones.` : '') +
  (prepared.focus ? ` The user's research focus: "${prepared.focus}"; give it weight where the evidence allows.` : '')
const reviewing = Boolean(prepared.base_thread_id)
const baseJudgments = prepared.base_judgments || []

const SECTION_KEYS = Object.keys(SECTIONS).concat(['peers'])
SECTIONS.peers = {
  label: 'Peer comparison',
  ask: 'Compare the company with its peers using peers.json (one row per company, the same metric definitions, the latest fiscal year in the research range; "valuation" holds each company\'s P/E, P/S and market cap on the as-of date where its price was available). Cover scale (revenue), profitability (net margin), growth (revenue growth), cash generation (free cash flow, cash conversion), leverage (debt ratio) and, where present, valuation multiples; say where the company leads or lags and by how much. Cite the source IDs listed under each company\'s "sources" in peers.json. Mention a peer whose data is missing instead of guessing it. 4-8 claims.',
}
// Valuation: only when prepare could price the stock on the research dates.
if (prepared.valuation) {
  SECTION_KEYS.push('valuation')
  SECTIONS.valuation = {
    label: 'Valuation',
    agentType: 'valuation-analyst',
    ask: 'Read valuation.json (multiples at each fiscal year end and on the as-of date, from actual closing prices and reported share counts) and metrics.json. Say where the stock trades now (P/E, P/S, free-cash-flow yield) against its own history in the range, and what the change in multiples says next to the change in earnings growth and margins. Cite the valuation row IDs (for example "valuation:as_of") and price IDs, and the metric source IDs for the fundamentals. Do not compute new multiples or forecast a price. 3-6 claims.',
  }
}
// Seconds each analyst took, returned with the result for the run record.
const agentSeconds = {}
// A specialist the session does not offer falls back to the SEC analyst.
const sectionTask = (section) => {
  const prompt = `${context}\nTask (${section}): ${SECTIONS[section].ask}\n${CITE}\nReturn {"claims": [{"text": "...", "sources": ["..."]}]}.`
  const started = Date.now()
  const run = (agentType) => agent(prompt, { agentType, label: SECTIONS[section].label, schema: CLAIMS })
    .then((result) => { agentSeconds[section] = Math.round((Date.now() - started) / 100) / 10; return result })
  const specialist = SECTIONS[section].agentType
  return specialist ? run(specialist).catch((e) => { log(`${section}: ${specialist} unavailable (${String(e && e.message || e)}); using sec-analyst`); return run('sec-analyst') }) : run('sec-analyst')
}
const tasks = SECTION_KEYS.map((section) => () => sectionTask(section))
if (reviewing) {
  tasks.push(() => agent(
    `${context}\nThis version reviews an earlier version of the same research. comparison.json lists the filings that are new since the base cutoff, restated values, new periods and items that cannot be compared.\n` +
    'Task (changes): summarize what changed since the base version and why it matters: the new filings, the most significant new-period figures and any restatement. 3-6 claims.\n' +
    `${CITE}\nReturn {"claims": [{"text": "...", "sources": ["..."]}]}.`,
    { agentType: 'sec-analyst', label: 'Changes since base', schema: CLAIMS },
  ))
}
if (!reviewing || baseJudgments.length === 0) {
  tasks.push(() => agent(
    `${context}\nTask (core judgments): state the 3-5 core investment-research judgments the evidence supports about this company — durable claims about its business quality, growth, profitability, cash generation or risk that a later filing could confirm or contradict. Each is one sentence, specific and testable, with citations.\n` +
    `${CITE}\nReturn {"judgments": [{"statement": "...", "sources": ["..."]}]}.`,
    { agentType: 'sec-analyst', label: 'Core judgments', schema: JUDGMENTS },
  ))
}
for (const judgment of reviewing ? baseJudgments.slice(0, 8) : []) {
  tasks.push(() => agent(
    `${context}\nThis version reviews an earlier version. comparison.json lists what changed since the base cutoff.\n` +
    `Task (judgment review ${judgment.id}): test this earlier judgment against the evidence now available, especially the new filings: "${judgment.statement}".\n` +
    'Give a verdict: "support" (new evidence confirms it), "weaken" (new evidence contradicts part of it), "mixed" (evidence points both ways) or "insufficient" (nothing new bears on it). Explain the reason in one or two sentences. If the verdict is weaken or mixed, propose a revised statement in proposed_statement; otherwise repeat the original.\n' +
    `${CITE}\nReturn {"verdict": "...", "reason": "...", "proposed_statement": "...", "sources": ["..."]}.`,
    { agentType: 'sec-analyst', label: `Review ${judgment.id}`, schema: REVIEW },
  ))
}

const results = await parallel(tasks)
const analysis = {}
const sectionNames = SECTION_KEYS.concat(reviewing ? ['changes'] : [])
sectionNames.forEach((section, i) => { if (results[i] && Array.isArray(results[i].claims)) analysis[section] = results[i].claims })
let next = sectionNames.length
const judgments = { candidates: [], reviews: [] }
if (!reviewing || baseJudgments.length === 0) {
  const proposed = results[next++]
  if (proposed && Array.isArray(proposed.judgments)) judgments.candidates = proposed.judgments
}
for (const judgment of reviewing ? baseJudgments.slice(0, 8) : []) {
  const review = results[next++]
  if (review) judgments.reviews.push({ ...review, base_id: judgment.id })
}

phase('Seal delivery')
const sealed = await research('finalize', { analysis, judgments })
return {
  status: sealed.state,
  errors: sealed.errors,
  gaps: sealed.gaps,
  claims: sealed.claims,
  judgments: sealed.judgments,
  dropped: sealed.dropped,
  comparison: prepared.comparison,
  peers: prepared.peers,
  timings_s: { collect: collected.wall_s, prepare: prepared.wall_s, finalize: sealed.wall_s, analysts: agentSeconds },
}
