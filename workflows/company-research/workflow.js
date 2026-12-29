export const meta = { name: 'company-research', description: 'SEC point-in-time company research, alone or against up to four peers: programs collect, calculate, brief and seal; evidence analysts write each section closed-book from a program-built brief, the program and a verifier check every claim, writers fix only what failed while the editor reads what passed, and the program fills what is still missing once' }

// The dispatches, receipts, revisions and the check-verify-revise loop are the
// shared library's (workflows/_lib/gate.js, the global `gate`); this script
// holds what is particular to the research: its parts, the editor who reads
// what passed, the reviews of earlier judgments and the sealed delivery.
// A sentence as the lists of removed content quote it.
const brief = (text) => { const s = String(text || ''); return s.length > 400 ? `${s.slice(0, 400)}…` : s }
const { roleOf, attempt, ask, validCitations, verify, FIXES, list, strings, STATUS } = gate

// Dispatch schemas are capped at five levels of nesting (schema_max_depth), so
// list items are pinned by their required keys only; the program check and
// finalize test every text and citation anyway.
const CLAIMS = gate.claimsSchema(14)
const JUDGMENTS = {
  type: 'object',
  properties: { status: STATUS, judgments: list(5, ['statement', 'sources']), open_questions: strings(6), needs: strings(6) },
  required: ['status', 'judgments'],
}
const REVIEWS = {
  type: 'object',
  properties: { status: STATUS, reviews: list(4, ['base_id', 'verdict', 'reason', 'sources']), open_questions: strings(6) },
  required: ['status', 'reviews'],
}
const EDIT = {
  type: 'object',
  properties: {
    summary: { type: 'array', maxItems: 5, items: { type: 'object', required: ['text', 'sources'] } },
    focus: { type: 'array', maxItems: 2, items: { type: 'object', required: ['text', 'sources'] } },
    drop: { type: 'array', maxItems: 20, items: { type: 'object', required: ['ref', 'reason'] } },
    judgment_conflicts: { type: 'array', maxItems: 12, items: { type: 'object', required: ['id', 'reason'] } },
  },
  required: ['summary', 'drop', 'judgment_conflicts'],
}

// Timeouts per kind of work (seconds); a child that times out or fails is sent
// once more. A closed-book child answers in one model call, so these bound a
// stuck call, not a search through files. Set from real runs
// (152 writes: p95 60 s, max 160 s; 154 checks: p95 37 s, max 119 s; the
// editor on low reasoning: under 100 s), and wide enough for a provider writing
// at half its speed: a reply cut off costs the section. A silent one is resent
// after a minute by the closed-book middleware.
const TIMEOUT = { write: 360, verify: 240, edit: 360 }

const TASKS = {
  business: { label: 'Business', ask: 'Describe what the company does: segments, products and services, customers, geography and business model, as the latest annual filing states them. 4-8 claims.' },
  trends: { label: 'Financial trends', ask: 'Explain the financial trends across the whole research range: revenue growth, gross, operating and net margins, cash flow and capex, shareholder returns, balance sheet and net debt, and the recent quarters. Explain each anomaly the shared brief lists, citing the filing paragraph that gives its reason. Take every number from the tables in the shared brief (cite the ID in the last column) and explanations from the MD&A and earnings-release paragraphs. Do not compute numbers the tables do not hold. Write only about measures the tables hold for this company. 5-10 claims.' },
  risks: { label: 'Risks', ask: 'Summarize the most material risks the filings disclose, and any risk visible in the financial data (for example rising liabilities or falling cash conversion). 4-8 claims.' },
  valuation: { label: 'Valuation', agentType: 'valuation-analyst', ask: 'Say where the stock trades on the as-of date (P/E, P/S, free-cash-flow yield) against its own history in the range, and what the change in multiples says next to the change in growth and margins. Use only the valuation table and the annual table. Do not compute new multiples or forecast a price. 3-6 claims.' },
  peers: { label: 'Peer comparison', ask: 'Compare the company with its peers using the peer table: scale (revenue), growth, profitability (net margin), cash generation (free cash flow, cash conversion), leverage (debt ratio) and multiples; say where the company leads or lags and by how much. Mention a peer whose data is missing instead of guessing it. 4-8 claims.' },
  changes: { label: 'Changes since base', ask: 'This version reviews an earlier version of the same research. Summarize what changed since the base version and why it matters: each new filing, the most significant new-period figures and any restatement. 3-6 claims.' },
}
// What a bank, lender, broker or insurer is measured by (the shared brief's
// tables follow the same kind, decided from its SIC code and its disclosures).
const KIND_ASKS = {
  bank: {
    trends: 'Explain the financial trends across the whole research range: net revenue and its growth, net interest income and noninterest income, the efficiency ratio, the provision for credit losses, deposits and loans, profitability (net margin, ROE, ROA), shareholder returns and the recent quarters. Net interest margin and capital ratios only as the filing paragraphs state them. Do not write gross or operating margin, EBITDA, operating cash flow, free cash flow, capex or net debt: they do not apply to a bank. Explain each anomaly the shared brief lists, citing the filing paragraph that gives its reason. Take every number from the tables in the shared brief and explanations from the MD&A and earnings-release paragraphs. Write only about measures the tables hold for this company. 5-10 claims.',
    valuation: 'Say where the stock trades on the as-of date (P/E, P/S) against its own history in the range, and what the change in multiples says next to the change in growth and profitability. Free-cash-flow yield does not apply to a bank. Use only the valuation table and the annual table. Do not compute new multiples or forecast a price. 3-6 claims.',
    peers: 'Compare the company with its peers using the peer table: scale (revenue), growth, profitability (net margin, ROE), leverage and multiples; say where the company leads or lags and by how much. Free cash flow and cash conversion do not apply to banks. Mention a peer whose data is missing instead of guessing it. 4-8 claims.',
  },
  insurance: {
    trends: 'Explain the financial trends across the whole research range: revenue and its growth, earned premiums, claims and the loss ratio, profitability (net margin, ROE, ROA), cash flow, shareholder returns, the balance sheet and the recent quarters. A combined ratio only as the filing paragraphs state it. Explain each anomaly the shared brief lists, citing the filing paragraph that gives its reason. Take every number from the tables in the shared brief. Write only about measures the tables hold for this company. 5-10 claims.',
  },
}
KIND_ASKS.lender = KIND_ASKS.bank
KIND_ASKS.broker = { ...KIND_ASKS.bank, trends: KIND_ASKS.bank.trends.replace('the provision for credit losses, deposits and loans, ', '') }

const VIEW_ASK = ' Open each claim with a short phrase naming its subject and a full-width colon, such as 利润率：. Then add 2-3 claims marked "view": true that interpret those facts for an investor instead of repeating them.'
const READ = new Set(['business', 'trends', 'risks', 'valuation', 'peers'])
const CITE = 'Write in Simplified Chinese for an investor: plain sentences, one point per claim and at most about 120 characters (split a longer one), amounts in 亿 of the reporting currency the shared brief names (亿美元 for USD) or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Use a separate string per ID, never concatenate IDs. Cite only IDs that appear in this message: table IDs (short IDs such as fact:revenue:FY2024 or fact:revenue:FY2025Q3 are fine), paragraph IDs and accession numbers. You may also write a short ID in braces inside the sentence, such as {fact:revenue:FY2025Q3}, and the program puts in the exact figure and its source. You have no tools and cannot open files: everything you may use is in this message. Every number in a sentence must come from a cited source. ' + gate.VIEW + ' ' + gate.CALC + ' If the evidence cannot support part of the task, say so in open_questions or needs instead of guessing.'

// The task note every dispatch carries.
const envelope = (goal, deliverable, acceptance) => gate.taskNote({ goal, inputs: '上面的共用简报和本段证据', deliverable, acceptance })

phase('Prepare data')
// The peers start with the main company: their SEC reads share one rate limit
// across processes, and none of them needs the main company's snapshot.
const peerCiks = (await research('scope', {})).peers || []
const peerRun = parallel(peerCiks.map((cik) => () =>
  research('collect_peer', { cik }).catch((e) => ({ cik, error: String(e && e.message || e) }))))
let collected
try {
  collected = await research('collect')
} catch (e) {
  await peerRun
  throw e
}
const peerResults = await peerRun
const peerErrors = peerResults.filter((r) => r && r.error)
if (peerErrors.length) log(`${peerErrors.length} peer(s) unavailable: ${peerErrors.map((r) => r.cik).join(', ')}`)
const prepared = await research('prepare')
const root = prepared.root
if (prepared.state === 'invalid') throw new Error('研究校验失败，停止交付')
if (prepared.state === 'blocked') {
  const sealed = await research('finalize')
  return { status: 'blocked', collect: collected, prepare: prepared, finalize: sealed }
}

phase('Write analysis')
const common = (await research('brief', { task: 'common' })).text
const briefOf = async (task) => (await research('brief', { task })).text
const reviewing = Boolean(prepared.base_thread_id)
const baseJudgments = prepared.base_judgments || []
const sections = (prepared.sections || ['business', 'trends', 'risks']).filter((s) => TASKS[s])
const industry = prepared.industry || 'general'
const askOf = (section) => (((KIND_ASKS[industry] || {})[section]) || TASKS[section].ask) + (READ.has(section) ? VIEW_ASK : '')
// What the user adds while the research runs, read here and before the editor.
// It directs attention inside the evidence and the format; it moves neither
// the cutoff nor the checks. Fixed before the parts are written, so a part's
// later prompts still open exactly as its first one did.
const requests = []
const listen = async () => {
  const fresh = (await inbox()).map((m) => String(m.text).slice(0, 1000))
  requests.push(...fresh)
  if (fresh.length) log(`收到 ${fresh.length} 条补充要求`)
  return fresh.length ? `\n## 用户中途补充的要求\n${fresh.map((x) => `- ${x}`).join('\n')}\n只在本任务的证据和格式范围内体现；证据没有覆盖的写进 open_questions 或略过，不要猜。` : ''
}
const added = await listen()
const agentSeconds = {}
const timed = (key, run) => {
  const started = Date.now()
  return run().then((result) => { agentSeconds[key] = Math.round((Date.now() - started) / 100) / 10; return result })
}
// Units of work: each is written, checked, verified and, where something
// failed, revised once and verified again.
const units = []
for (const section of sections) {
  const brief = await briefOf(section)
  const task = TASKS[section]
  units.push({
    key: section, kind: 'claims', field: 'text', label: task.label, agentType: task.agentType || 'sec-analyst', brief,
    write: () => `${common}\n${brief}\n${envelope(askOf(section), '{"status", "claims": [{"text", "sources", "view"?, "calc"?}], "open_questions", "needs"}', '覆盖本段证据开头列出的每一项；每个数字和判断都有引用；分析句说出表格里看不到的东西，不复述数字')}${added}\n${CITE}\nReturn {"status": "done", "claims": [{"text": "...", "sources": ["..."]}], "open_questions": [], "needs": []}.`,
  })
}
if (!reviewing || baseJudgments.length === 0) {
  const brief = await briefOf('judgments')
  units.push({
    key: 'judgments', kind: 'judgments', field: 'statement', label: 'Core judgments', agentType: 'sec-analyst', brief,
    write: () => `${common}\n${brief}\n${envelope('State the 3-5 core investment-research judgments the evidence supports about this company — durable claims about business quality, growth, profitability, cash generation or risk that a later filing could confirm or contradict. Each is one sentence, specific and testable: a conclusion you draw, resting on the figures it cites and held to the standard of a claim marked "view": true, never a list of figures.' + (prepared.focus ? ' At least one judgment answers the research focus.' : ''), '{"status", "judgments": [{"statement", "sources", "calc"?}], "open_questions", "needs"}', '每条判断可被后续财报检验，有引用')}${added}\n${CITE}\nReturn {"status": "done", "judgments": [{"statement": "...", "sources": ["..."]}], "open_questions": [], "needs": []}.`,
  })
}
// Reviews in batches of up to four judgments, each with its own brief. As few
// batches as four per batch needs, but even: the largest batch sets the pace,
// so five judgments go 3 + 2, not 4 + 1.
const reviewTargets = reviewing ? baseJudgments : []
const perBatch = Math.ceil(reviewTargets.length / Math.max(1, Math.ceil(reviewTargets.length / 4))) || 4
let batchId = 0
for (let i = 0; i < reviewTargets.length;) {
  const batch = [], briefs = [], seen = new Set()
  while (batch.length < perBatch && i < reviewTargets.length) {
    const judgment = reviewTargets[i]
    const brief = await briefOf(`review-${judgment.id}`)
    // Keep each paragraph or multi-line table intact. Later briefs retain
    // the ID and point to the full block already included in this dispatch.
    const compact = brief.replace(/^\[([^\]\n]+)\] [^\n]*(?:\n(?!\[|#|\n)[^\n]+)*/gm,
      (block, id) => seen.has(block) ? '[' + id + '] 见本批上文' : (seen.add(block), block))
    if (batch.length && common.length + briefs.join('\n').length + compact.length > 150000) break
    batch.push(judgment)
    briefs.push(compact)
    i++
  }
  units.push({
    // The supplement for a review batch reads the first judgment's brief.
    key: `reviews${++batchId}`, kind: 'reviews', field: 'reason', label: `Review ${batch.map((j) => j.id).join(' ')}`, agentType: 'sec-analyst', brief: briefs.join('\n'), targets: batch.map((j) => j.id),
    briefName: `review-${batch[0].id}`,
    write: () => `${common}\n${briefs.join('\n')}\n${envelope(`Test each earlier judgment above (${batch.map((j) => j.id).join(', ')}) against the evidence now available, especially the new filings. For each give a verdict: "support" (new evidence confirms it), "weaken" (new evidence contradicts part of it), "mixed" (evidence points both ways) or "insufficient" (nothing new bears on it); the reason in one or two sentences; and, when the verdict is weaken or mixed and the evidence supports a narrower wording, that wording in proposed_statement (otherwise leave it out: the verdict and reason stand on their own).`, '{"status", "reviews": [{"base_id", "verdict", "reason", "proposed_statement", "sources"}]}', '每条旧判断都有一个结论和引用')}${added}\n${CITE}\nReturn {"status": "done", "reviews": [{"base_id": "J1", "verdict": "...", "reason": "...", "proposed_statement": "...", "sources": ["..."]}], "open_questions": []}.`,
  })
}
const schemaOf = { claims: CLAIMS, judgments: JUDGMENTS, reviews: REVIEWS }
const itemsOf = (unit, result) => (result && Array.isArray(result[unit.kind])) ? result[unit.kind] : null

// Stages: each part's draft and its checked final text are saved as they
// finish, so a resumed run (args.resume) skips what an earlier run completed.
// The stamp ties a stage to this preparation; a stage from other briefs is ignored.
const resuming = prepared.repair || Boolean(typeof args !== 'undefined' && args && args.resume)
const stamp = JSON.stringify([7, prepared.fingerprint, prepared.as_of || null, sections, baseJudgments, prepared.briefs || null])
const stageOf = async (key) => {
  if (!resuming) return null
  const got = await research('stage', { key }).catch(() => null)
  return got && got.data && got.data.stamp === stamp ? got.data : null
}
const save = (key, data) => research('save', { key, data: { stamp, ...data } }).catch((e) => log(`could not save stage ${key}: ${String(e && e.message || e)}`))
for (const unit of units) {
  unit.q = gate.freshRecord()
  // Settles when this part's first check is done: the editor reads only what
  // passed it, so it starts as soon as every part has been checked once.
  unit.firstPass = new Promise((resolve) => { unit.passed = resolve })
  const finished = await stageOf(`done-${unit.key}`)
  const drafted = finished ? null : await stageOf(`draft-${unit.key}`)
  const stage = finished || drafted
  if (stage) {
    unit.items = stage.items
    unit.open = stage.open || []
    unit.needs = stage.needs || []
    unit.supplement = stage.supplement || null
  }
  if (finished) {
    unit.finished = true
    unit.q = { ...unit.q, ...finished.q }
    unit.firstPassed = Array.isArray(finished.first_passed) ? finished.first_passed : null
  }
  unit.restored = Boolean(stage)
}
const restored = units.filter((u) => u.restored).map((u) => u.key)
if (restored.length) log(`resuming: ${restored.length} part(s) restored (${restored.join(', ')})`)
// Every earlier judgment a batch was given gets a verdict: one whose review was
// not returned, or was removed by the checks, stays as it was ("insufficient",
// no new wording), so the judgments tab and the next review still list it.
const coverReviews = (unit) => {
  if (unit.kind !== 'reviews' || !unit.items) return
  const given = new Set(unit.items.map((r) => r && r.base_id))
  for (const id of unit.targets || []) {
    if (given.has(id)) continue
    const removed = unit.q.removed.some(r => r.base_id === id)
    unit.items.push({
      base_id: id,
      verdict: 'insufficient',
      reason: removed ? '这次复核的结论没有通过核对，原判断保持不变。' : '这次复核没有给出结论，原判断保持不变。',
      sources: [],
    })
  }
}
// The stage keeps which claims passed the first check, so a resumed run hands
// the editor exactly what the first run's editor read.
const finish = (unit) => {
  coverReviews(unit)
  const firstPassed = (unit.items || []).map((item, i) => unit.frozen && unit.frozen.has(item) ? i : -1).filter((i) => i >= 0)
  return save(`done-${unit.key}`, { items: unit.items, open: unit.open, needs: unit.needs || [], supplement: unit.supplement || null, q: unit.q, first_passed: firstPassed })
}

// What the writer said it lacks, looked up by the program (no model call).
const fetchSupplement = async (unit) => {
  const needs = (unit.needs || []).slice(0, 6)
  if (!needs.length) return null
  const extra = await research('supplement', { task: unit.briefName || unit.key, needs }).catch((e) => {
    log(`${unit.key}: supplement failed (${String(e && e.message || e)})`)
    return null
  })
  unit.supplement = { section: unit.key, needs, paragraphs: (extra && extra.paragraphs) || 0, used: false }
  if (extra && extra.paragraphs) unit.supplementText = `\n${extra.text}`
  return extra && extra.paragraphs ? extra : null
}
// The arithmetic behind a sentence goes with it, and with a summary of it.
const calcOf = (items) => {
  const calc = [...new Set(items.flatMap((x) => Array.isArray(x.calc) ? x.calc : []))].slice(0, 8)
  return calc.length ? { calc } : {}
}
const FIELDS = {
  claims: '"text", "sources", "view"?, "calc"?',
  judgments: '"statement", "sources", "calc"?',
  reviews: '"base_id", "verdict", "reason", "proposed_statement", "sources", "calc"?',
}
const MAX_ITEMS = { claims: 14, judgments: 5, reviews: 4 }
// The program check of a whole part, as the gate asks for it.
const kindOf = (unit) => unit.kind === 'judgments' ? 'candidates' : unit.kind
const programCheck = (unit) => async (items) => {
  const kind = kindOf(unit)
  const section = kind === 'claims'
  const report = await research('check', { unit: unit.key,
    analysis: section ? { [unit.key]: items } : {},
    judgments: section ? {} : { [kind]: items },
  })
  const result = section ? report.sections[unit.key] : report.judgments[kind]
  const issues = ((result && result.issues) || []).slice()
  for (const [claim, item] of items.entries()) {
    const invalidReview = unit.kind === 'reviews' && !['support', 'weaken', 'mixed', 'insufficient'].includes(item.verdict)
    if ((!item.sources.length || invalidReview) && !issues.some(x => x.claim === claim)) {
      issues.push({ claim, problem: '引用或判断格式错误，请检查 verdict 并逐项列出来源 ID' })
    }
  }
  return { issues, fixes: result && result.fixes, ok: Boolean(result) || !prepared.fingerprint }
}
const normalize = (unit) => {
  unit.items = (unit.items || []).map(item => validCitations(item) ? item : { ...item, sources: [] })
  // A judgment is the analyst's own conclusion, so it is judged as one.
  if (unit.kind === 'judgments') unit.items = unit.items.map(item => ({ ...item, view: true }))
  if (unit.kind === 'reviews') {
    unit.items = unit.items.filter((r, i, all) => r && unit.targets.includes(r.base_id) &&
      all.findIndex(v => v && v.base_id === r.base_id) === i)
  }
}
// What the gate needs to know about each part.
for (const unit of units) {
  const reviews = unit.kind === 'reviews'
  Object.assign(unit, {
    evidence: `${common}\n${unit.brief}`,
    writer: { agentType: unit.agentType, timeout: TIMEOUT.write },
    verifier: { timeout: TIMEOUT.verify },
    fields: FIELDS[unit.kind],
    disputes: !reviews,
    readers: 2,
    max: MAX_ITEMS[unit.kind],
    check: programCheck(unit),
    normalize,
    lookup: reviews && !unit.briefName ? null : fetchSupplement,
    onFirstPass: () => unit.passed(),
    ...(reviews ? {
      keep: (before) => ({ base_id: before.base_id }),
      mayAdd: (item, all) => unit.targets.includes(item.base_id) && !all.some((r) => r.base_id === item.base_id),
      absent: (items) => unit.targets.filter((id) => !items.some((r) => r.base_id === id)).map((id) => '漏掉判断 ' + id),
    } : {}),
  })
}

const reuse = prepared.reuse || {}
const processUnit = async (unit) => {
  try {
    if (unit.finished) {
      unit.frozen = new Set((unit.items || []).filter((_, i) => !unit.firstPassed || unit.firstPassed.includes(i)))
      unit.passed()
      if (prepared.repair) await finish(unit)
      return
    }
    if (!unit.restored && unit.key === 'business' && reuse.claims && reuse.claims.length) {
      unit.items = reuse.claims
      unit.open = []
    }
    if (!unit.items) {
      const opts = { label: unit.label, schema: schemaOf[unit.kind], timeout: TIMEOUT.write }
      const draft = await timed(unit.key, async () => {
        const reply = await attempt(unit.write(), roleOf(unit.agentType, opts))
        if (reply.ok || reply.reason !== 'refused' || unit.agentType === 'sec-analyst') return reply.value
        log(`${unit.key}: specialist unavailable, sec-analyst writes it`)
        unit.agentType = unit.writer.agentType = 'sec-analyst'
        return ask(unit.write(), roleOf(unit.agentType, opts))
      })
      unit.items = itemsOf(unit, draft) || []
      unit.open = draft ? [...(draft.open_questions || []), ...(draft.needs || [])] : []
      // A blocked writer's open questions are what it lacks too.
      unit.needs = draft ? ((draft.needs || []).length ? draft.needs : draft.status === 'blocked' ? (draft.open_questions || []) : []) : []
      if (draft) await save(`draft-${unit.key}`, { items: unit.items, open: unit.open, needs: unit.needs })
    }
    await gate.verified(unit)
    coverReviews(unit)
    if (!unit.q.unchecked.length) await finish(unit)
  } catch (e) {
    unit.passed()
    throw e
  }
}

// --- the editor: starts once every part has been checked once -----------------
// It reads only the claims that passed both checks, so it runs while the
// writers revise what failed. Its summary and focus answer restate passed
// claims; its corrections, the focus answer and any sentence the program
// cannot confirm go to one verifier, alongside the parts' own second checks.
const editor = { drop: [], judgment_conflicts: [], ran: false }
const editorRun = async () => {
  await Promise.all(units.map((u) => u.firstPass))
  const rowsOf = new Map() // ref -> {item, unit, text, sources}
  const listingParts = []
  for (const unit of units) {
    const passed = (unit.items || []).filter((item) => unit.frozen && unit.frozen.has(item))
    if (unit.kind === 'claims') {
      if (!passed.length) continue
      listingParts.push(`### ${unit.key}\n` + passed.map((c, k) => {
        rowsOf.set(`${unit.key}:${k}`, { item: c, unit, text: c.text, sources: c.sources })
        return `${unit.key}:${k} ${JSON.stringify(c)}`
      }).join('\n'))
    }
  }
  const judgmentUnit = units.find((u) => u.kind === 'judgments')
  const candidates = judgmentUnit ? (judgmentUnit.items || []).filter((j) => judgmentUnit.frozen && judgmentUnit.frozen.has(j)) : []
  listingParts.push('### judgments\n' + candidates.map((j, k) => {
    rowsOf.set(`J${k + 1}`, { item: j, unit: judgmentUnit, text: j.statement, sources: j.sources })
    return `J${k + 1} ${JSON.stringify(j)}`
  }).join('\n'))
  const reviewRows = []
  for (const unit of units.filter((u) => u.kind === 'reviews')) {
    for (const r of (unit.items || []).filter((x) => unit.frozen && unit.frozen.has(x))) {
      reviewRows.push(`${r.base_id} ${JSON.stringify(r)}`)
      rowsOf.set(r.base_id, { item: r, unit, text: [r.reason, r.proposed_statement].filter(Boolean).join(' '), sources: r.sources || [] })
    }
  }
  listingParts.push('### reviews\n' + reviewRows.join('\n'))
  const listing = listingParts.join('\n')
  // A resumed run whose parts were all finished keeps the editor's earlier pass too.
  const prior = units.every(u => u.finished) ? await stageOf('editor') : null
  const editorStage = prior && prior.listing === listing ? prior : null
  const late = editorStage ? '' : await listen()
  const edited = editorStage ? editorStage.edited : rowsOf.size ? await timed('editor', () => ask(
    `${common}\n${envelope(
      'Read the whole research below as its editor. (1) List sentences that repeat another (keep the better-sourced one) and sentences that contradict another (keep the one the evidence supports better) in drop with kind "duplicate" or "conflict", by their ref such as "trends:3". (2) List core judgments (J1...) or reviews (by base_id) that the analysis does not support or contradicts, in judgment_conflicts. When a narrow correction is possible, include replacement with the corrected statement and sources (for reviews: verdict, reason, proposed_statement, sources). Do not invent evidence. (3) Write a 3-5 sentence executive summary that only restates what the analysis and judgments already say: lead with what matters most to an investor, and carry the most important readings (claims marked "view": true) as well as the facts. Set "view": true on a sentence that states a conclusion or an opinion, not on one that reports figures. For each sentence give basis: the refs of the claims or judgments it restates (such as "trends:3" or "J2", never one you drop); cite only the source IDs those claims cite, and write every number exactly as they write it. A sentence that keeps to this is accepted by the program without another check.' + (prepared.focus ? ` (4) In focus, answer the research focus "${prepared.focus}" in one or two cited sentences, from the analysis only, each with its basis.` : ''),
      '{"summary": [{"text", "sources", "basis", "view"?}], "focus": [{"text", "sources", "basis", "view"?}], "drop": [{"ref", "kind", "reason"}], "judgment_conflicts": [{"id", "reason"}]}',
      '摘要不引入新事实；删除建议必须说明理由',
    )}${added}${late}\n## 全文（已通过核对的句子）\n${listing}\n${CITE}`,
    roleOf('research-editor', { label: 'Editor', schema: EDIT, timeout: TIMEOUT.edit, essential: true }),
  )) : null
  editor.ran = Boolean(edited)
  if (!edited) return { edited: null, rowsOf, listing }

  const dropped = new Set() // passed items the editor drops (by identity)
  const dropRefs = new Set()
  for (const item of edited.drop || []) {
    const ref = String(item.ref || '')
    const row = rowsOf.get(ref)
    if (!row || row.unit.kind !== 'claims') continue
    dropRefs.add(ref)
    dropped.add(row.item)
    editor.drop.push({ section: row.unit.key, ...(item.kind === 'conflict' ? { kind: 'conflict' } : {}), text: brief(row.text || ''), reason: String(item.reason || '') })
  }
  const conflicts = new Set((edited.judgment_conflicts || []).map(c => String(c.id || '')))
  if (editorStage) {
    // Saved only after a clean pass: its summary and focus were checked then.
    const keep = (item) => ({ text: item.text, sources: item.sources, ...(item.view ? { view: true } : {}), ...calcOf([item]) })
    return { edited, rowsOf, listing, dropped, conflicts, corrected: [], editorStage, rejected: [],
      summary: (edited.summary || []).map(keep), focus: (edited.focus || []).map(keep) }
  }
  // Proposed corrections: the program checks each first; the editor cannot
  // certify its own replacement.
  const corrections = []
  for (const conflict of edited.judgment_conflicts || []) {
    const { id, replacement } = conflict
    const row = rowsOf.get(String(id || ''))
    if (!row || !replacement || !validCitations(replacement) || !replacement.sources.length || corrections.some(c => c.id === id)) continue
    const review = row.unit.kind === 'reviews'
    if (row.unit.kind === 'claims') continue
    if (review && (!['support', 'mixed', 'weaken', 'insufficient'].includes(replacement.verdict) || !replacement.reason)) continue
    if (!review && !replacement.statement) continue
    const item = review ? { ...replacement, base_id: id } : { statement: replacement.statement, sources: replacement.sources, ...calcOf([replacement, row.item]) }
    corrections.push({ id, item, row, kind: review ? 'reviews' : 'candidates', unit: row.unit, reason: conflict.reason })
  }
  const proposed = (await parallel(corrections.map((c) => async () => {
    const check = await research('check', { unit: 'correction' + c.id, judgments: { [c.kind]: [c.item] } })
    const result = check.judgments[c.kind]
    if (!result || result.issues.length) return null
    for (const fix of result.fixes || []) {
      c.item = { ...c.item, sources: fix.sources }
      for (const f of ['statement', 'reason', 'proposed_statement']) if (typeof fix[f] === 'string') c.item[f] = fix[f]
    }
    return c
  }))).filter(Boolean)

  // The summary: a sentence whose basis claims all passed and stay, whose
  // numbers each appear in them and whose sources are theirs restates checked
  // text, and the program accepts it.
  let items = [], n = 0, programIssues = [], section = null
  const numbersIn = (text) => (String(text || '').match(/\d[\d,]*(?:\.\d+)?/g) || []).map(x => x.replace(/,/g, ''))
  const basisOf = (item) => {
    const same = (row) => row.text === item.text && JSON.stringify(row.sources) === JSON.stringify(item.sources)
    const refs = Array.isArray(item.basis) && item.basis.length ? item.basis.map(String)
      : [...rowsOf.keys()].filter(ref => same(rowsOf.get(ref))).slice(0, 1)
    const rows = refs.map(ref => (dropRefs.has(ref) || conflicts.has(ref)) ? null : rowsOf.get(ref))
    return refs.length && rows.every(Boolean) ? rows : null
  }
  const restates = (item) => {
    const rows = basisOf(item)
    if (!rows) return false
    const sources = new Set(rows.flatMap(r => r.sources || []))
    const numbers = new Set(rows.flatMap(r => numbersIn(r.text)))
    return item.sources.length > 0 && item.sources.every(s => sources.has(s)) && numbersIn(item.text).every(x => numbers.has(x))
  }
  // A focus answer only when the research has a focus.
  if (!prepared.focus) edited.focus = []
  if ((edited.summary || []).length || (edited.focus || []).length) {
    items = [...(edited.summary || []), ...(edited.focus || [])].map(item => validCitations(item) ? item : { ...item, sources: [] })
      .map(item => ({ ...item, ...calcOf((basisOf(item) || []).map(r => r.item)) }))
    n = (edited.summary || []).length
    const program = await research('check', { unit: 'summary', analysis: { summary: items } })
    section = program.sections && program.sections.summary
    for (const fix of (section && section.fixes) || []) {
      if (!items[fix.claim]) continue
      items[fix.claim] = { ...items[fix.claim], sources: fix.sources, ...(typeof fix.text === 'string' ? { text: fix.text } : {}) }
    }
    programIssues = ((section && section.issues) || []).filter((x) => x.claim != null)
    // A sentence whose numbers the program cannot match often cites fewer
    // sources than the checked claims it restates. Add the sources of those
    // claims and let the program check it once more: no model call.
    const widened = new Map()
    for (const i of new Set(programIssues.map(x => x.claim))) {
      if (!Number.isInteger(i) || !items[i]) continue
      const wanted = numbersIn(items[i].text)
      const rows = basisOf(items[i]) || [...rowsOf.entries()]
        .filter(([ref, row]) => !dropRefs.has(ref) && !conflicts.has(ref) && numbersIn(row.text).some(x => wanted.includes(x)))
        .map(([, row]) => row)
      const sources = [...new Set([...items[i].sources, ...rows.flatMap(r => r.sources || [])])]
      if (sources.length > items[i].sources.length && sources.length <= 12) widened.set(i, { ...items[i], sources })
    }
    if (widened.size) {
      const order = [...widened.keys()]
      const again = await research('check', { unit: 'summarysources', analysis: { summary: order.map(i => widened.get(i)) } })
      const rechecked = again.sections && again.sections.summary
      if (rechecked) {
        order.forEach((i, k) => {
          if (rechecked.issues.some(x => x.claim === k)) return
          const fix = (rechecked.fixes || []).find(f => f.claim === k)
          items[i] = { ...widened.get(i), ...(fix ? { sources: fix.sources } : {}) }
          programIssues = programIssues.filter(x => x.claim !== i)
          editor.widened = (editor.widened || 0) + 1
        })
      }
    }
  }
  const failed = (i) => programIssues.some(x => x.claim === i) || !items[i].sources.length || (prepared.fingerprint && !section)
  const restated = items.map((item, i) => i < n && !failed(i) && restates(item))
  const pending = items.map((_, i) => i).filter(i => !failed(i) && !restated[i])
  const toCheck = [
    ...proposed.map(c => [c, { ...c.item, check: `Replacement for ${c.id}. The editor found: ${c.reason}` }]),
    ...pending.map(i => [i, { ...items[i], check: i < n ? 'Executive summary sentence: may only restate its basis claims.' : `Answer to the research focus "${prepared.focus}": must answer it and only restate its basis claims.` }]),
  ]
  let receipt = { issues: [], confirmed: new Set(toCheck.map((_, k) => k)), missing: [] }
  if (toCheck.length) {
    const briefs = [...new Set(proposed.map(c => c.unit.brief))]
    const unit = { label: 'Summary and corrections', verifier: { timeout: TIMEOUT.verify }, evidence: [common, ...briefs, '## 正文（摘要和研究重点回答只能转述这里的内容）', listing].join('\n') }
    receipt = await verify(unit, toCheck.map(([, item], k) => [k, item]), [], 1, { essential: true })
  }
  editor.post_checks = toCheck.length ? 1 : 0
  editor.restated = restated.filter(Boolean).length
  editor.checked_indexes = pending
  const okAt = (k) => receipt && receipt.confirmed.has(k) && !receipt.issues.some((x) => x.claim === k) && !receipt.issues.some((x) => x.claim == null)
  const reasonAt = (k) => receipt ? (receipt.issues.filter(x => x.claim === k || x.claim === null).map(x => x.problem).join('；') || '核验员没有给出结论') : '核验员未返回有效回执'
  const corrected = []
  proposed.forEach((c, k) => { if (okAt(k)) corrected.push(c) })
  const rejected = new Map()
  items.forEach((_, i) => {
    if (failed(i)) {
      rejected.set(i, programIssues.filter(x => x.claim === i).map(x => x.problem).join('；') || '缺少引用或程序回执')
      return
    }
    const k = pending.indexOf(i)
    if (k >= 0 && !okAt(proposed.length + k)) rejected.set(i, reasonAt(proposed.length + k))
  })
  // The editor says which sentences are conclusions; one that rests on
  // readings alone is a reading whatever it says.
  const isView = (item) => item.view === true || Boolean((basisOf(item) || []).length && basisOf(item).every((r) => r.unit.kind === 'claims' && r.item.view === true))
  const keep = (item) => ({ text: item.text, sources: item.sources, ...(isView(item) ? { view: true } : {}), ...calcOf([item]) })
  return {
    edited, rowsOf, listing, dropped, conflicts, corrected, editorStage,
    summary: items.slice(0, n).filter((_, i) => !rejected.has(i)).map(keep),
    focus: items.slice(n).filter((_, i) => !rejected.has(n + i)).map(keep),
    rejected: [...rejected].map(([i, reason]) => ({ section: i < n ? 'summary' : 'focus', text: brief(items[i].text), reason })),
  }
}

phase('Check and verify')
const [, editorResult] = await Promise.all([
  parallel(units.map(unit => () => processUnit(unit))),
  editorRun().catch((e) => { log(`editor failed: ${String(e && e.message || e)}`); return null }),
])

phase('Edit')
// Reconcile: the editor's drops and corrections, then the parts as checked.
const quality = {
  schedule: units.map(u => ({ section: u.key, role: u.agentType, brief_chars: u.brief.length, original: u.q.original || 0, rounds: u.q.rounds || [],
    reason: u.restored ? '恢复' : u.key === 'business' ? (reuse.reason || "重新分析") : '适用分析' })),
  fingerprint: prepared.fingerprint || null,
  industry,
  supplemented: units.filter((u) => u.supplement).map((u) => u.supplement),
  autofixed: units.flatMap((u) => u.q.autofixed || []),
  expanded: units.reduce((n, u) => n + (u.q.expanded || 0), 0),
  withdrawn: units.flatMap((u) => u.q.withdrawn || []),
  program_issues: units.reduce((n, u) => n + (u.q.program || 0), 0),
  verifier_issues: units.reduce((n, u) => n + (u.q.verifier || 0), 0),
  revised: units.filter((u) => u.q.revised).map((u) => u.key),
  removed: units.flatMap((u) => u.q.removed),
  disputed: units.flatMap((u) => u.q.disputed || []),
  unchecked: units.flatMap((u) => u.q.unchecked),
  open_questions: Object.fromEntries(units.filter((u) => u.open && u.open.length).map((u) => [u.key, u.open])),
  uncovered: Object.fromEntries(units.filter((u) => (u.q.uncovered || []).length).map((u) => [u.key, u.q.uncovered])),
  verifier_notes: Object.fromEntries(units.filter((u) => (u.q.notes || []).length).map((u) => [u.key, u.q.notes])),
  resumed: restored,
  ...(requests.length ? { user_requests: requests } : {}),
}
quality.first_issues = quality.program_issues + quality.verifier_issues

const analysis = {}
const judgments = { candidates: [], reviews: [] }
const dropped = (editorResult && editorResult.edited && editorResult.dropped) || new Set()
for (const unit of units) {
  const kept = (unit.items || []).filter((item) => !dropped.has(item))
  if (unit.kind === 'claims') { if (kept.length) analysis[unit.key] = kept }
  else if (unit.kind === 'judgments') judgments.candidates = kept
  else judgments.reviews = judgments.reviews.concat(kept)
}
// A revised claim the editor never saw may repeat a kept one: same sources and
// the same figures. The earlier (passed) one stays; no model call.
const signature = (item) => JSON.stringify([[...(item.sources || [])].sort(), (String(item.text || '').match(/\d[\d,]*(?:\.\d+)?/g) || []).sort()])
const seenSignatures = new Set()
for (const unit of units.filter((u) => u.kind === 'claims')) for (const item of analysis[unit.key] || []) if (unit.frozen && unit.frozen.has(item)) seenSignatures.add(signature(item))
for (const unit of units.filter((u) => u.kind === 'claims')) {
  if (!analysis[unit.key]) continue
  analysis[unit.key] = analysis[unit.key].filter((item) => {
    if (unit.frozen && unit.frozen.has(item)) return true
    const sig = signature(item)
    if ((item.sources || []).length && (String(item.text).match(/\d/)) && seenSignatures.has(sig)) {
      quality.removed.push({ section: unit.key, text: brief(item.text), reason: '与另一句重复（相同来源和数字）' })
      return false
    }
    seenSignatures.add(sig)
    return true
  })
  if (!analysis[unit.key].length) delete analysis[unit.key]
}
if (editorResult && editorResult.edited) {
  const { conflicts, corrected } = editorResult
  for (const c of corrected) {
    const rows = c.kind === 'reviews' ? judgments.reviews : judgments.candidates
    const at = rows.indexOf(c.row.item)
    if (at >= 0) { rows[at] = c.item; conflicts.delete(c.id) }
  }
  editor.corrected = corrected.map((c) => c.id).filter((id) => !conflicts.has(id)).sort()
  // A judgment the analysis contradicts and no checked correction replaced
  // is removed and recorded; the set still counts as delivered when at least
  // three judgments stay (a review keeps its old judgment instead).
  const conflictItems = new Set([...conflicts].map((id) => editorResult.rowsOf.get(id)).filter(Boolean).map((r) => r.item))
  judgments.candidates = judgments.candidates.filter((j) => {
    if (!conflictItems.has(j)) return true
    quality.removed.push({ section: 'judgments', text: brief(j.statement), reason: '与正文冲突，没有可用的修正' })
    return false
  })
  for (const review of judgments.reviews) {
    if (!conflictItems.has(review)) continue
    review.verdict = 'insufficient'
    review.reason = '复核与正文存在冲突，原判断保持不变。'
    review.sources = []
    delete review.proposed_statement
  }
  for (const row of editorResult.rejected) quality.removed.push(row)
  if (editorResult.summary.length) analysis.summary = editorResult.summary
  if (editorResult.focus.length) analysis.focus = editorResult.focus
  editor.judgment_conflicts = (editorResult.edited.judgment_conflicts || []).map((c) => ({ id: String(c.id || ''), reason: String(c.reason || '') }))
  if (!editorResult.editorStage && !quality.unchecked.length && !editorResult.rejected.length && !corrected.length) {
    await save('editor', { edited: { ...editorResult.edited, summary: editorResult.summary, focus: editorResult.focus }, listing: editorResult.listing })
  }
} else if (units.some((u) => (u.items || []).length)) {
  quality.unchecked.push('editor')
}
if (judgmentUnit() && judgments.candidates.length < 3 && !quality.unchecked.includes('judgments') && units.some((u) => u.kind === 'judgments' && (u.q.original || 0) > 0)) {
  quality.unchecked.push('judgments')
}
function judgmentUnit() { return units.find((u) => u.kind === 'judgments') }

// --- fill-in: one bounded round for what the reader still lacks ---------------
// The summary or focus answer, rewritten from the final text when the editor's
// was missing or rejected, and the checklist items a part still does not
// cover, written from its brief. One write and one check each, in parallel;
// nothing is retried past that.
const fillIn = []
// A disputed conclusion stays in its own part: the summary leaves it out.
const settled = (rows) => rows.map((c, i) => [c, i]).filter(([c]) => !c.counter)
const finalListing = Object.entries(analysis).filter(([k]) => !['summary', 'focus'].includes(k)).map(([section, rows]) =>
  `### ${section}\n` + settled(rows).map(([c, i]) => `${section}:${i} ${JSON.stringify(c)}`).join('\n')).join('\n') +
  '\n### judgments\n' + settled(judgments.candidates).map(([j, i]) => `J${i + 1} ${JSON.stringify(j)}`).join('\n')
const finalRows = new Map()
for (const [section, rows] of Object.entries(analysis)) if (!['summary', 'focus'].includes(section)) settled(rows).forEach(([c, i]) => finalRows.set(`${section}:${i}`, c))
settled(judgments.candidates).forEach(([j, i]) => finalRows.set(`J${i + 1}`, { text: j.statement, sources: j.sources, ...calcOf([j]) }))
const wantSummary = prepared.fingerprint && !analysis.summary && finalRows.size > 0
const wantFocus = prepared.focus && !analysis.focus && finalRows.size > 0
const gaps = units.filter((u) => u.kind === 'claims' && (u.q.uncovered || []).length && analysis[u.key])
if (wantSummary || wantFocus || gaps.length) {
  phase('Fill in')
  const jobs = []
  if (wantSummary || wantFocus) {
    jobs.push(async () => {
      const reply = await agent(
        `${common}\n${envelope(
          (wantSummary ? 'Write a 3-5 sentence executive summary that only restates the checked analysis below, in "summary". ' : '') +
          (wantFocus ? `Answer the research focus "${prepared.focus}" in one or two sentences from the analysis below only, in "focus". ` : '') +
          'For each sentence give basis: the refs of the claims it restates (such as "trends:3" or "J2"); cite only the source IDs those claims cite and write every number exactly as they write it.',
          '{"summary": [{"text", "sources", "basis"}], "focus": [{"text", "sources", "basis"}], "drop": [], "judgment_conflicts": []}',
          '只转述下面已核实的内容，不引入新事实')}\n## 定稿正文\n${finalListing}\n${CITE}`,
        roleOf('research-editor', { label: 'Fill in summary', schema: EDIT, timeout: TIMEOUT.edit, essential: true }),
      ).catch(() => null)
      if (!reply) return
      const rows = [...(wantSummary ? (reply.summary || []) : []).map((x) => ['summary', x]), ...(wantFocus ? (reply.focus || []) : []).map((x) => ['focus', x])]
        .filter(([, x]) => validCitations(x))
        .map(([where, x]) => [where, { ...x, ...calcOf((Array.isArray(x.basis) ? x.basis : []).map((ref) => finalRows.get(String(ref))).filter(Boolean)) }])
      if (!rows.length) return
      const program = await research('check', { unit: 'fillsummary', analysis: { summary: rows.map(([, x]) => x) } })
      const sec = program.sections && program.sections.summary
      const bad = new Set(((sec && sec.issues) || []).map((x) => x.claim))
      const candidates = rows.map(([where, x], i) => [where, { text: x.text, sources: x.sources, basis: x.basis, ...(x.view === true ? { view: true } : {}), ...calcOf([x]) }, i]).filter(([, , i]) => !bad.has(i))
      if (!candidates.length) return
      const receipt = await verify({ label: 'Fill-in summary', verifier: { timeout: TIMEOUT.verify }, evidence: `${common}\n## 定稿正文（只能转述这里的内容）\n${finalListing}` },
        candidates.map(([where, x], k) => [k, { text: x.text, sources: x.sources, check: where === 'focus' ? `Answer to the research focus "${prepared.focus}": must answer it and only restate the final text.` : 'Executive summary sentence: may only restate the final text.' }]), [], 1, { essential: true })
      if (!receipt) return
      candidates.forEach(([where, x], k) => {
        if (!receipt.confirmed.has(k) || receipt.issues.some((r) => r.claim === k || r.claim == null)) return
        analysis[where] = [...(analysis[where] || []), { text: x.text, sources: x.sources, ...(x.view ? { view: true } : {}), ...calcOf([x]) }]
      })
      fillIn.push({ part: 'summary', summary: (analysis.summary || []).length, focus: (analysis.focus || []).length })
    })
  }
  for (const unit of gaps) {
    jobs.push(async () => {
      const kept = analysis[unit.key]
      const reply = await agent(
        `${unit.write()}${unit.supplementText || ''}\n## 已核实的句子（不要改）\n${kept.map((c, i) => `${i}. ${JSON.stringify(c)}`).join('\n')}\n## 还没有覆盖\n${JSON.stringify(unit.q.uncovered)}\nAdd only what the evidence in this message supports for the items not yet covered, as {"fixes": [{"index": null, "text", "sources", "view"?, "calc"?}]}. When the evidence is not there, return {"fixes": []}.`,
        roleOf(unit.agentType, { label: `Fill in ${unit.label}`, schema: FIXES, timeout: TIMEOUT.write }),
      ).catch(() => null)
      const adds = ((reply && reply.fixes) || []).filter((f) => f && f.index == null && typeof f.text === 'string' && f.text.trim() && validCitations(f)).map((f) => ({ text: f.text, sources: f.sources, ...(f.view === true ? { view: true } : {}), ...calcOf([f]) })).slice(0, 4)
      if (!adds.length) { fillIn.push({ part: unit.key, added: 0 }); return }
      const program = await research('check', { unit: unit.key, analysis: { [unit.key]: [...kept, ...adds] } })
      const sec = program.sections && program.sections[unit.key]
      const all = [...kept, ...adds]
      for (const fix of (sec && sec.fixes) || []) {
        if (fix.claim < kept.length || !all[fix.claim]) continue
        all[fix.claim] = { ...all[fix.claim], sources: fix.sources, ...(typeof fix.text === 'string' ? { text: fix.text } : {}) }
      }
      const bad = new Set(((sec && sec.issues) || []).map((x) => x.claim))
      const rows = all.map((x, i) => [i, x]).filter(([i]) => i >= kept.length && !bad.has(i))
      if (!rows.length) { fillIn.push({ part: unit.key, added: 0 }); return }
      const receipt = await verify(unit, rows, [], 2, {}, kept.map((c) => `- ${JSON.stringify(c)}`).join('\n'))
      const good = rows.filter(([i]) => receipt && receipt.confirmed.has(i) && !receipt.issues.some((r) => r.claim === i))
      analysis[unit.key] = [...kept, ...good.map(([, x]) => x)]
      if (good.length && sec) {
        // The items still missing after the additions.
        const now = await research('check', { unit: unit.key, analysis: { [unit.key]: analysis[unit.key] } })
        const left = ((now.sections && now.sections[unit.key] && now.sections[unit.key].issues) || []).filter((x) => x.claim == null).map((x) => x.problem)
        quality.uncovered[unit.key] = left
        if (!left.length) delete quality.uncovered[unit.key]
      }
      fillIn.push({ part: unit.key, added: good.length })
    })
  }
  await parallel(jobs)
}
quality.fill_in = fillIn
const stillMissing = []
if (prepared.fingerprint && !analysis.summary) stillMissing.push('summary')
if (prepared.focus && !analysis.focus) stillMissing.push('focus')
for (const key of stillMissing) if (!quality.unchecked.includes(key)) quality.unchecked.push(key)
quality.editor = editor
quality.verified = Object.fromEntries(Object.entries(analysis).map(([section, rows]) => [section, rows.map(r => [r.text, r.sources])]))
quality.verified.candidates = judgments.candidates.map(r => [r.statement, r.sources])
quality.verified.reviews = judgments.reviews.filter(r => r.sources && r.sources.length).map(r => [r.base_id, r.reason, ['mixed', 'weaken'].includes(r.verdict) ? (r.proposed_statement || null) : null, r.sources])
quality.pending_reviews = judgments.reviews.filter(r => !r.sources || !r.sources.length).map(r => r.base_id)

phase('Seal delivery')
const sealed = await research('finalize', { analysis, judgments, quality })
// What the main agent reports from, without opening files.
return {
  status: sealed.state,
  root,
  files: ['report.html', 'research.xlsx', 'quality.json'].map((name) => `${root}/${name}`),
  supplemented: quality.supplemented.map((s) => s.section),
  resumed: restored,
  ...(requests.length ? { user_requests: requests } : {}),
  errors: sealed.errors,
  gaps: sealed.gaps,
  claims: sealed.claims,
  judgments: sealed.judgments,
  dropped: sealed.dropped,
  quality: sealed.quality,
  delivery: sealed.delivery,
  comparison: prepared.comparison,
  peers: prepared.peers,
  timings_s: { collect: collected.wall_s, prepare: prepared.wall_s, finalize: sealed.wall_s, analysts: agentSeconds },
  next: 'Report to the user from this result alone, then end the turn. Do not open, re-check or extend the research files: the result card check is the verification.',
}
