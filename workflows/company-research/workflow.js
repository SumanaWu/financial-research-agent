export const meta = { name: 'company-research', description: 'SEC point-in-time company research, alone or against up to four peers: programs collect, calculate, brief and seal; evidence analysts write each section from a program-built brief, the program and a verifier check every claim, writers revise once, an editor reads the whole and writes the summary' }

// Dispatch schemas are capped at five levels of nesting (schema_max_depth), so
// list items are pinned by their required keys only; the program check and
// finalize test every text and citation anyway.
const CLAIMS = {
  type: 'object',
  properties: {
    status: { type: 'string', enum: ['done', 'partial', 'blocked'] },
    claims: { type: 'array', maxItems: 14, items: { type: 'object', required: ['text', 'sources'] } },
    open_questions: { type: 'array', maxItems: 6, items: { type: 'string' } },
    needs: { type: 'array', maxItems: 6, items: { type: 'string' } },
  },
  required: ['status', 'claims'],
}
const JUDGMENTS = {
  type: 'object',
  properties: {
    status: { type: 'string', enum: ['done', 'partial', 'blocked'] },
    judgments: { type: 'array', maxItems: 5, items: { type: 'object', required: ['statement', 'sources'] } },
    open_questions: { type: 'array', maxItems: 6, items: { type: 'string' } },
  },
  required: ['status', 'judgments'],
}
const REVIEWS = {
  type: 'object',
  properties: {
    status: { type: 'string', enum: ['done', 'partial', 'blocked'] },
    reviews: { type: 'array', maxItems: 4, items: { type: 'object', required: ['base_id', 'verdict', 'reason', 'sources'] } },
    open_questions: { type: 'array', maxItems: 6, items: { type: 'string' } },
  },
  required: ['status', 'reviews'],
}
const VERDICT = {
  type: 'object',
  properties: {
    pass: { type: 'boolean' },
    issues: { type: 'array', maxItems: 30, items: { type: 'object', required: ['claim', 'problem'] } },
  },
  required: ['pass', 'issues'],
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

// Timeouts per kind of work (seconds); a child that times out or fails is sent once more.
const TIMEOUT = { write: 300, verify: 180, edit: 240 }

const TASKS = {
  business: { label: 'Business', ask: 'Describe what the company does: segments, products and services, customers, geography and business model, as the latest annual filing states them. 4-8 claims.' },
  trends: { label: 'Financial trends', ask: 'Explain the financial trends across the whole research range: revenue growth, gross, operating and net margins, cash flow and capex, shareholder returns, balance sheet and net debt, and the recent quarters. Explain each anomaly the shared brief lists, citing the filing paragraph that gives its reason. Take every number from the tables in the shared brief (cite the ID in the last column) and explanations from the MD&A and earnings-release paragraphs. Do not compute numbers the tables do not hold. 5-10 claims.' },
  risks: { label: 'Risks', ask: 'Summarize the most material risks the filings disclose, and any risk visible in the financial data (for example rising liabilities or falling cash conversion). 4-8 claims.' },
  valuation: { label: 'Valuation', agentType: 'valuation-analyst', ask: 'Say where the stock trades on the as-of date (P/E, P/S, free-cash-flow yield) against its own history in the range, and what the change in multiples says next to the change in growth and margins. Use only the valuation table and the annual table. Do not compute new multiples or forecast a price. 3-6 claims.' },
  peers: { label: 'Peer comparison', ask: 'Compare the company with its peers using the peer table: scale (revenue), growth, profitability (net margin), cash generation (free cash flow, cash conversion), leverage (debt ratio) and multiples; say where the company leads or lags and by how much. Mention a peer whose data is missing instead of guessing it. 4-8 claims.' },
  changes: { label: 'Changes since base', ask: 'This version reviews an earlier version of the same research. Summarize what changed since the base version and why it matters: each new filing, the most significant new-period figures and any restatement. 3-6 claims.' },
}

const CITE = 'Write in Simplified Chinese for an investor: plain sentences, figures in 亿美元 or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Cite only IDs that appear in the two briefs, or that you saw yourself in a file of the research folder. Every number in a sentence must come from a cited source. Do not explain causes the evidence does not state. If the evidence cannot support part of the task, say so in open_questions or needs instead of guessing.'

// The task note every dispatch carries: goal, inputs, scope, deliverable and acceptance.
const envelope = (goal, deliverable, acceptance) =>
  `## 任务单\n- 目标：${goal}\n- 输入：上面的共用简报和本段证据（研究文件夹 ${root}）\n- 范围：只用研究文件夹里的材料，不联网，不改文件\n- 交付：${deliverable}\n- 验收：${acceptance}\n`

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
const agentSeconds = {}
const timed = (key, run) => {
  const started = Date.now()
  return run().then((result) => { agentSeconds[key] = Math.round((Date.now() - started) / 100) / 10; return result })
}
// One more try after a failure or timeout; null when both fail.
const twice = async (run) => { const first = await run(); return first || run() }

// Units of work: each is written, checked, verified, maybe revised, then edited.
const units = []
for (const section of sections) {
  const brief = await briefOf(section)
  const task = TASKS[section]
  units.push({
    key: section, kind: 'claims', field: 'text', label: task.label, agentType: task.agentType || 'sec-analyst', brief,
    write: () => `${common}\n${brief}\n${envelope(task.ask, '{"status", "claims": [{"text", "sources"}], "open_questions", "needs"}', '覆盖本段证据开头列出的每一项；每个数字和判断都有引用')}\n${CITE}\nReturn {"status": "done", "claims": [{"text": "...", "sources": ["..."]}], "open_questions": [], "needs": []}.`,
  })
}
if (!reviewing || baseJudgments.length === 0) {
  const brief = await briefOf('judgments')
  units.push({
    key: 'judgments', kind: 'judgments', field: 'statement', label: 'Core judgments', agentType: 'sec-analyst', brief,
    write: () => `${common}\n${brief}\n${envelope('State the 3-5 core investment-research judgments the evidence supports about this company — durable claims about business quality, growth, profitability, cash generation or risk that a later filing could confirm or contradict. Each is one sentence, specific and testable.' + (prepared.focus ? ' At least one judgment answers the research focus.' : ''), '{"status", "judgments": [{"statement", "sources"}], "open_questions"}', '每条判断可被后续财报检验，有引用')}\n${CITE}\nReturn {"status": "done", "judgments": [{"statement": "...", "sources": ["..."]}], "open_questions": []}.`,
  })
}
// Reviews in batches of up to four judgments, each with its own brief.
const reviewTargets = reviewing ? baseJudgments : []
for (let i = 0; i < reviewTargets.length; i += 4) {
  const batch = reviewTargets.slice(i, i + 4)
  const briefs = []
  for (const judgment of batch) briefs.push(await briefOf(`review-${judgment.id}`))
  units.push({
    key: `reviews${i / 4 + 1}`, kind: 'reviews', field: 'reason', label: `Review ${batch.map((j) => j.id).join(' ')}`, agentType: 'sec-analyst', brief: briefs.join('\n'), targets: batch.map((j) => j.id),
    write: () => `${common}\n${briefs.join('\n')}\n${envelope(`Test each earlier judgment above (${batch.map((j) => j.id).join(', ')}) against the evidence now available, especially the new filings. For each give a verdict: "support" (new evidence confirms it), "weaken" (new evidence contradicts part of it), "mixed" (evidence points both ways) or "insufficient" (nothing new bears on it); the reason in one or two sentences; and, when the verdict is weaken or mixed, a revised statement in proposed_statement (otherwise repeat the original).`, '{"status", "reviews": [{"base_id", "verdict", "reason", "proposed_statement", "sources"}]}', '每条旧判断都有一个结论和引用')}\n${CITE}\nReturn {"status": "done", "reviews": [{"base_id": "J1", "verdict": "...", "reason": "...", "proposed_statement": "...", "sources": ["..."]}], "open_questions": []}.`,
  })
}
const schemaOf = { claims: CLAIMS, judgments: JUDGMENTS, reviews: REVIEWS }
const itemsOf = (unit, result) => (result && Array.isArray(result[unit.kind])) ? result[unit.kind] : null

// Stages: each part's draft and its checked final text are saved as they
// finish, so a resumed run (args.resume) skips what an earlier run completed.
// The stamp ties a stage to this preparation; a stage from other briefs is ignored.
const resuming = Boolean(typeof args !== 'undefined' && args && args.resume)
const stamp = JSON.stringify([prepared.as_of || null, sections, baseJudgments.map((j) => j.id), prepared.briefs || null])
const stageOf = async (key) => {
  if (!resuming) return null
  const got = await research('stage', { key }).catch(() => null)
  return got && got.data && got.data.stamp === stamp ? got.data : null
}
const save = (key, data) => research('save', { key, data: { stamp, ...data } }).catch((e) => log(`could not save stage ${key}: ${String(e && e.message || e)}`))
const withExtra = (unit, extra) => {
  if (!extra) return
  const write = unit.write
  unit.extra = extra
  unit.write = () => `${write()}\n${extra}`
  unit.brief = `${unit.brief}\n${extra}`
}
for (const unit of units) {
  unit.q = { program: 0, verifier: 0, revised: false, removed: [], unchecked: [], uncovered: [] }
  const finished = await stageOf(`done-${unit.key}`)
  const drafted = finished ? null : await stageOf(`draft-${unit.key}`)
  const stage = finished || drafted
  if (stage) {
    withExtra(unit, stage.extra)
    unit.items = stage.items
    unit.open = stage.open || []
    unit.supplement = stage.supplement || null
  }
  if (finished) { unit.finished = true; unit.q = finished.q }
  unit.restored = Boolean(stage)
}
const restored = units.filter((u) => u.restored).map((u) => u.key)
if (restored.length) log(`resuming: ${restored.length} part(s) restored (${restored.join(', ')})`)
const fresh = units.filter((u) => !u.restored)

// 1. First drafts, all at once.
const drafts = await parallel(fresh.map((unit) => () => timed(unit.key, () =>
  twice(() => agent(unit.write(), { agentType: unit.agentType, label: unit.label, schema: schemaOf[unit.kind], timeout: TIMEOUT.write })
    // A dispatch error (not a failed run, which returns null) means the
    // specialist is not offered here: the SEC analyst writes the part instead.
    .catch((e) => {
      if (unit.agentType === 'sec-analyst') return null
      log(`${unit.key}: ${unit.agentType} unavailable (${String(e && e.message || e)}); using sec-analyst`)
      unit.agentType = 'sec-analyst'
      return agent(unit.write(), { agentType: 'sec-analyst', label: unit.label, schema: schemaOf[unit.kind], timeout: TIMEOUT.write })
    })))))
fresh.forEach((unit, i) => {
  unit.draft = drafts[i]
  unit.items = itemsOf(unit, drafts[i])
  unit.open = (drafts[i] && [...(drafts[i].open_questions || []), ...(drafts[i].needs || [])]) || []
})

// 2. A writer that said what it lacks gets the folder's other evidence for it and one more try.
const wanting = fresh.filter((unit) => unit.draft && unit.kind !== 'reviews' &&
  (((unit.draft.needs || []).length) || unit.draft.status === 'blocked'))
await parallel(wanting.map((unit) => async () => {
  const draft = unit.draft
  const needs = ((draft.needs || []).length ? draft.needs : (draft.open_questions || [])).slice(0, 6)
  if (!needs.length) return
  const extra = await research('supplement', { task: unit.key, needs }).catch((e) => {
    log(`${unit.key}: supplement failed (${String(e && e.message || e)})`)
    return null
  })
  if (!extra || !extra.paragraphs) {
    unit.supplement = { section: unit.key, needs, paragraphs: 0, rewritten: false }
    return
  }
  withExtra(unit, extra.text)
  const again = await agent(
    `${unit.write()}\n## 你上一稿说缺少\n${JSON.stringify(needs)}\nThe supplement above is what the research folder holds for that. Write the part again, complete, using it; whatever is still missing goes in open_questions.`,
    { agentType: unit.agentType, label: `${unit.label} (supplemented)`, schema: schemaOf[unit.kind], timeout: TIMEOUT.write },
  ).catch(() => null)
  const items = itemsOf(unit, again)
  if (items) {
    unit.items = items
    unit.open = [...(again.open_questions || []), ...(again.needs || [])]
  }
  unit.supplement = { section: unit.key, needs, paragraphs: extra.paragraphs, rewritten: Boolean(items) }
}))
await parallel(fresh.filter((u) => u.items).map((unit) => () =>
  save(`draft-${unit.key}`, { items: unit.items, open: unit.open, extra: unit.extra || null, supplement: unit.supplement || null })))

// The drafts as finalize and the program check read them.
const payload = () => {
  const analysis = {}
  const judgments = { candidates: [], reviews: [] }
  for (const unit of units) {
    if (!unit.items) continue
    if (unit.kind === 'claims') analysis[unit.key] = unit.items
    else if (unit.kind === 'judgments') judgments.candidates = unit.items
    else judgments.reviews = judgments.reviews.concat(unit.items)
  }
  return { analysis, judgments }
}
// Program issues of one unit, by claim index (reviews are numbered across batches).
const programIssues = (report, unit) => {
  if (unit.kind === 'claims') return ((report.sections || {})[unit.key] || {}).issues || []
  const group = ((report.judgments || {})[unit.kind === 'judgments' ? 'candidates' : 'reviews'] || {}).issues || []
  if (unit.kind === 'judgments') return group
  const offset = units.filter((u) => u.kind === 'reviews' && u.items && units.indexOf(u) < units.indexOf(unit)).reduce((n, u) => n + u.items.length, 0)
  return group.filter((issue) => issue.claim === null || (issue.claim >= offset && issue.claim < offset + unit.items.length))
    .map((issue) => issue.claim === null ? issue : { ...issue, claim: issue.claim - offset })
}
const numbered = (unit) => (unit.items || []).map((item, i) => `${i}. ${JSON.stringify(item)}`).join('\n')
const verify = (unit, issues, round) => twice(() => agent(
  `${common}\n${unit.brief}\n${envelope(
    `Check the draft "${unit.label}" below claim by claim: does each cited paragraph or value really support the sentence; does any sentence go beyond the evidence (causes, forecasts, comparisons without a source); does any number disagree with the briefs? The program has already found the problems listed; confirm or add to them.`,
    '{"pass", "issues": [{"claim": <index>, "problem", "fix"}]}',
    '只核事实和引用，不评价文笔；每个问题都写出依据',
  )}\nThe two briefs above are the evidence the writer had.\n## 草稿（第 ${round} 稿）\n${numbered(unit)}\n## 程序发现的问题\n${JSON.stringify(issues)}\nReturn {"pass": true|false, "issues": [{"claim": 0, "problem": "...", "fix": "..."}]}.`,
  { agentType: 'verifier', label: `Verify ${unit.label}${round > 1 ? ' (revised)' : ''}`, schema: VERDICT, timeout: TIMEOUT.verify },
))
// Every earlier judgment a batch was given gets a verdict: one whose review was
// not returned, or was removed by the checks, stays as it was ("insufficient",
// no new wording), so the judgments tab and the next review still list it.
const coverReviews = (unit) => {
  if (unit.kind !== 'reviews' || !unit.items) return
  const given = new Set(unit.items.map((r) => r && r.base_id))
  for (const id of unit.targets || []) {
    if (given.has(id)) continue
    const removed = unit.q.removed.some((r) => r.section === unit.key)
    unit.items.push({
      base_id: id,
      verdict: 'insufficient',
      reason: removed ? '这次复核的结论没有通过核对，原判断保持不变。' : '这次复核没有给出结论，原判断保持不变。',
      sources: [],
    })
  }
}
const finish = (unit) => { coverReviews(unit); return save(`done-${unit.key}`, { items: unit.items, open: unit.open, extra: unit.extra || null, supplement: unit.supplement || null, q: unit.q }) }

phase('Check and verify')
const open = units.filter((unit) => unit.items && !unit.finished)
const firstCheck = open.length ? await research('check', payload()) : {}
const verdicts = await parallel(open.map((unit) => () => verify(unit, programIssues(firstCheck, unit), 1)))
open.forEach((unit, i) => {
  const fromProgram = programIssues(firstCheck, unit)
  const fromVerifier = (verdicts[i] && verdicts[i].issues) || []
  if (!verdicts[i]) unit.q.unchecked.push(unit.key)
  unit.issues = fromProgram.concat(fromVerifier.map((v) => ({ claim: v.claim, problem: v.problem, fix: v.fix || '', by: 'verifier' })))
  unit.q.program = fromProgram.length
  unit.q.verifier = fromVerifier.length
})
// A part with nothing to fix is finished now.
await parallel(open.filter((unit) => !unit.issues.length).map((unit) => () => finish(unit)))

phase('Revise')
const toRevise = open.filter((unit) => unit.issues.length)
const revised = await parallel(toRevise.map((unit) => () => twice(() => agent(
  `${unit.write()}\n## 你的上一稿\n${numbered(unit)}\n## 核对发现的问题（程序和核验员）\n${JSON.stringify(unit.issues)}\nRevise the draft: fix every problem listed (correct the number or the citation, narrow the claim to what the evidence says, or delete the sentence), add a claim for each uncovered checklist item the evidence supports, and keep sentences that had no problem unchanged. Return the complete revised JSON in the same format.`,
  { agentType: unit.agentType, label: `Revise ${unit.label}`, schema: schemaOf[unit.kind], timeout: TIMEOUT.write },
))))
toRevise.forEach((unit, i) => {
  const items = itemsOf(unit, revised[i])
  if (items) { unit.items = items; unit.q.revised = true }
})
// Second check on what was revised: a claim still failing is removed, with its reason recorded.
if (toRevise.length) {
  const secondCheck = await research('check', payload())
  const second = await parallel(toRevise.map((unit) => () => verify(unit, programIssues(secondCheck, unit), 2)))
  toRevise.forEach((unit, i) => {
    const failing = programIssues(secondCheck, unit).filter((x) => x.claim !== null && !/^没有覆盖/.test(x.problem))
      .concat(((second[i] && second[i].issues) || []))
    if (!second[i]) unit.q.unchecked.push(`${unit.key} (revised)`)
    const drop = new Set(failing.map((x) => x.claim).filter((c) => Number.isInteger(c)))
    unit.items.forEach((item, index) => {
      if (drop.has(index)) {
        const reason = failing.filter((x) => x.claim === index).map((x) => x.problem).join('；')
        unit.q.removed.push({ section: unit.key, text: String(item[unit.field] || '').slice(0, 200), reason })
      }
    })
    unit.items = unit.items.filter((_, index) => !drop.has(index))
    unit.q.uncovered = programIssues(secondCheck, unit).filter((x) => x.claim === null).map((x) => x.problem)
  })
  await parallel(toRevise.map((unit) => () => finish(unit)))
}

// The record of what the checks found and did, across this run and any it resumed.
const quality = {
  supplemented: units.filter((u) => u.supplement).map((u) => u.supplement),
  program_issues: units.reduce((n, u) => n + u.q.program, 0),
  verifier_issues: units.reduce((n, u) => n + u.q.verifier, 0),
  revised: units.filter((u) => u.q.revised).map((u) => u.key),
  removed: units.flatMap((u) => u.q.removed),
  unchecked: units.flatMap((u) => u.q.unchecked),
  open_questions: Object.fromEntries(units.filter((u) => u.open && u.open.length).map((u) => [u.key, u.open])),
  uncovered: Object.fromEntries(units.filter((u) => u.q.uncovered.length).map((u) => [u.key, u.q.uncovered])),
  resumed: restored,
}
quality.first_issues = quality.program_issues + quality.verifier_issues

phase('Edit')
const finalDraft = payload()
const listing = Object.entries(finalDraft.analysis).map(([section, claims]) =>
  `### ${section}\n` + claims.map((c, i) => `${section}:${i} ${JSON.stringify(c)}`).join('\n')).join('\n') +
  '\n### judgments\n' + finalDraft.judgments.candidates.map((j, i) => `J${i + 1} ${JSON.stringify(j)}`).join('\n') +
  '\n### reviews\n' + finalDraft.judgments.reviews.map((r) => `${r.base_id} ${JSON.stringify(r)}`).join('\n')
// A resumed run whose parts were all finished keeps the editor's earlier pass too.
const editorStage = restored.length === units.length ? await stageOf('editor') : null
const edited = editorStage ? editorStage.edited : await twice(() => agent(
  `${common}\n${envelope(
    'Read the whole research below as its editor. (1) List sentences that repeat another (keep the better-sourced one) and sentences that contradict another (keep the one the evidence supports better) in drop, by their ref such as "trends:3". (2) List core judgments (J1...) or reviews (by base_id) that the analysis does not support or contradicts, in judgment_conflicts. (3) Write a 3-5 sentence executive summary that only restates what the analysis and judgments already say, each sentence citing the same source IDs that the claims it rests on cite.' + (prepared.focus ? ` (4) In focus, answer the research focus "${prepared.focus}" in one or two cited sentences, from the analysis only.` : ''),
    '{"summary": [{"text", "sources"}], "focus": [{"text", "sources"}], "drop": [{"ref", "reason"}], "judgment_conflicts": [{"id", "reason"}]}',
    '摘要不引入新事实；删除建议必须说明理由',
  )}\n## 全文\n${listing}\n${CITE}`,
  { agentType: 'research-editor', label: 'Editor', schema: EDIT, timeout: TIMEOUT.edit },
).catch(() => null))
if (edited && !editorStage) await save('editor', { edited })
const analysis = finalDraft.analysis
const editor = { drop: [], judgment_conflicts: [], ran: Boolean(edited) }
if (edited) {
  const dropRefs = new Set()
  for (const item of edited.drop || []) {
    const [section, index] = String(item.ref || '').split(':')
    if (analysis[section] && analysis[section][Number(index)]) {
      dropRefs.add(`${section}:${Number(index)}`)
      editor.drop.push({ section, text: String(analysis[section][Number(index)].text || '').slice(0, 200), reason: String(item.reason || '') })
    }
  }
  for (const section of Object.keys(analysis)) analysis[section] = analysis[section].filter((_, i) => !dropRefs.has(`${section}:${i}`))
  if (Array.isArray(edited.summary) && edited.summary.length) analysis.summary = edited.summary
  if (Array.isArray(edited.focus) && edited.focus.length) analysis.focus = edited.focus
  editor.judgment_conflicts = (edited.judgment_conflicts || []).map((c) => ({ id: String(c.id || ''), reason: String(c.reason || '') }))
} else {
  quality.unchecked.push('editor')
}
quality.editor = editor

phase('Seal delivery')
const sealed = await research('finalize', { analysis, judgments: finalDraft.judgments, quality })
// What the main agent reports from, without opening files.
return {
  status: sealed.state,
  root,
  files: ['report.html', 'research.xlsx', 'quality.json'].map((name) => `${root}/${name}`),
  supplemented: quality.supplemented.map((s) => s.section),
  resumed: restored,
  errors: sealed.errors,
  gaps: sealed.gaps,
  claims: sealed.claims,
  judgments: sealed.judgments,
  dropped: sealed.dropped,
  quality: sealed.quality,
  comparison: prepared.comparison,
  peers: prepared.peers,
  timings_s: { collect: collected.wall_s, prepare: prepared.wall_s, finalize: sealed.wall_s, analysts: agentSeconds },
  next: 'Report to the user from this result alone, then end the turn. Do not open, re-check or extend the research files: the result card check is the verification.',
}
