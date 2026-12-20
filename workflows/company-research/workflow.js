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

const CITE = 'Write in Simplified Chinese for an investor: plain sentences, figures in 亿美元 or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Use a separate string per ID, never concatenate IDs. Cite only IDs that appear in the two briefs, or that you saw yourself in a file of the research folder. Every number in a sentence must come from a cited source. Do not explain causes the evidence does not state. If the evidence cannot support part of the task, say so in open_questions or needs instead of guessing.'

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
let batchId = 0
for (let i = 0; i < reviewTargets.length;) {
  const batch = [], briefs = [], seen = new Set()
  while (batch.length < 4 && i < reviewTargets.length) {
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
    key: `reviews${++batchId}`, kind: 'reviews', field: 'reason', label: `Review ${batch.map((j) => j.id).join(' ')}`, agentType: 'sec-analyst', brief: briefs.join('\n'), targets: batch.map((j) => j.id),
    write: () => `${common}\n${briefs.join('\n')}\n${envelope(`Test each earlier judgment above (${batch.map((j) => j.id).join(', ')}) against the evidence now available, especially the new filings. For each give a verdict: "support" (new evidence confirms it), "weaken" (new evidence contradicts part of it), "mixed" (evidence points both ways) or "insufficient" (nothing new bears on it); the reason in one or two sentences; and, when the verdict is weaken or mixed, a revised statement in proposed_statement (otherwise repeat the original).`, '{"status", "reviews": [{"base_id", "verdict", "reason", "proposed_statement", "sources"}]}', '每条旧判断都有一个结论和引用')}\n${CITE}\nReturn {"status": "done", "reviews": [{"base_id": "J1", "verdict": "...", "reason": "...", "proposed_statement": "...", "sources": ["..."]}], "open_questions": []}.`,
  })
}
// Preserve the claim index. A malformed citation group must be rewritten,
// never truncated or sent to the host where it would abort the entire run.
const validCitations = item => typeof (item.text || item.reason || item.statement) === 'string' &&
  (item.text || item.reason || item.statement).length <= 2000 && (item.proposed_statement || '').length <= 2000 &&
  Array.isArray(item.sources) && item.sources.length <= 128 &&
  item.sources.every(s => typeof s === 'string' && s.length <= 200)
const schemaOf = { claims: CLAIMS, judgments: JUDGMENTS, reviews: REVIEWS }
const itemsOf = (unit, result) => (result && Array.isArray(result[unit.kind])) ? result[unit.kind] : null

// Stages: each part's draft and its checked final text are saved as they
// finish, so a resumed run (args.resume) skips what an earlier run completed.
// The stamp ties a stage to this preparation; a stage from other briefs is ignored.
const resuming = prepared.repair || Boolean(typeof args !== 'undefined' && args && args.resume)
const stamp = JSON.stringify([5, prepared.fingerprint, prepared.as_of || null, sections, baseJudgments, prepared.briefs || null])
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
// The drafts as finalize and the program check read them.
const payload = () => {
  const analysis = {}
  const judgments = { candidates: [], reviews: [] }
  for (const unit of units) {
    if (!unit.items || !unit.items.length) continue
    if (unit.kind === 'claims') analysis[unit.key] = unit.items
    else if (unit.kind === 'judgments') judgments.candidates = unit.items
    else judgments.reviews = judgments.reviews.concat(unit.items)
  }
  return { analysis, judgments }
}
const numbered = (unit) => (unit.items || []).map((item, i) => `${i}. ${JSON.stringify(item)}`).join('\n')
const verify = (unit, issues, round) => twice(async () => {
  const reply = await agent(
  `${common}\n${unit.brief}\n${envelope(
    `Check the draft "${unit.label}" below claim by claim: does each cited paragraph or value really support the sentence; does any sentence go beyond the evidence (causes, forecasts, comparisons without a source); does any number disagree with the briefs? The program has already found the problems listed; confirm or add to them.`,
    '{"pass", "issues": [{"claim": <index>, "problem", "fix"}]}',
    '只核事实和引用，不评价文笔；每个问题都写出依据',
  )}\nThe two briefs above are the evidence the writer had.\n## 草稿（第 ${round} 稿）\n${numbered(unit)}\n## 程序发现的问题\n${JSON.stringify(issues)}\nReturn {"pass": true|false, "issues": [{"claim": 0, "problem": "...", "fix": "..."}]}.`,
  { agentType: 'verifier', label: `Verify ${unit.label}${round > 1 ? ' (revised)' : ''}`, schema: VERDICT, timeout: TIMEOUT.verify },
  ).catch(() => null)
  if (!reply || !Array.isArray(reply.issues) || reply.pass !== (reply.issues.length === 0)) return null
  if (reply.issues.some(x => !x || !Number.isInteger(x.claim) || x.claim < 0 || x.claim >= unit.items.length || !String(x.problem || '').trim())) return null
  return reply
})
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
const finish = (unit) => { coverReviews(unit); return save(`done-${unit.key}`, { items: unit.items, open: unit.open, extra: unit.extra || null, supplement: unit.supplement || null, q: unit.q }) }


const supplement = async (unit, draft) => {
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
}
const reuse = prepared.reuse || {}
const processUnit = async (unit) => {
  if (unit.finished) { if (prepared.repair) await finish(unit); return }
  if (!unit.restored && unit.key === 'business' && reuse.claims && reuse.claims.length) {
    unit.items = reuse.claims
    unit.open = []
  }
  if (!unit.items) {
    const draft = await timed(unit.key, () => twice(async () => {
      try {
        return await agent(unit.write(), { agentType: unit.agentType, label: unit.label, schema: schemaOf[unit.kind], timeout: TIMEOUT.write })
      } catch (e) {
        if (unit.agentType !== 'sec-analyst') {
          log(`${unit.key}: specialist unavailable, retry with sec-analyst`)
          unit.agentType = 'sec-analyst'
        }
        return null
      }
    }))
    unit.items = itemsOf(unit, draft)
    unit.open = draft ? [...(draft.open_questions || []), ...(draft.needs || [])] : []
    if (draft && unit.kind !== 'reviews' && ((draft.needs || []).length || draft.status === 'blocked')) {
      await supplement(unit, draft)
    }
    if (unit.items) await save(`draft-${unit.key}`, { items: unit.items, open: unit.open, extra: unit.extra || null, supplement: unit.supplement || null })
  }
  const normalize = () => {
    unit.items = (unit.items || []).map(item => validCitations(item) ? item : { ...item, sources: [] })
    if (unit.kind === 'reviews') {
      unit.items = unit.items.filter((r, i, all) => r && unit.targets.includes(r.base_id) &&
        all.findIndex(v => v && v.base_id === r.base_id) === i)
    }
  }
  normalize()
  unit.q.original = unit.items.length
  const accepted = new Map()
  const check = async (round) => {
    const kind = unit.kind === 'judgments' ? 'candidates' : unit.kind
    const section = kind === 'claims'
    const report = await research('check', { unit: unit.key,
      analysis: section ? { [unit.key]: unit.items } : {},
      judgments: section ? {} : { [kind]: unit.items },
    })
    const result = section ? report.sections[unit.key] : report.judgments[kind]
    const issues = (result && result.issues) || []
    for (const [claim, item] of unit.items.entries()) {
      const invalidReview = unit.kind === 'reviews' && (
        !['support', 'weaken', 'mixed', 'insufficient'].includes(item.verdict) ||
        (['mixed', 'weaken'].includes(item.verdict) && !item.proposed_statement)
      )
      if ((!item.sources.length || invalidReview) && !issues.some(x => x.claim === claim)) {
        issues.push({ claim, problem: '引用或判断格式错误，请检查 verdict 并逐项列出来源 ID' })
      }
    }
    // Only reuse a positive receipt from this unit, at the same index and
    // with byte-identical wording, verdict and evidence. The program and
    // the editor still see the complete section.
    const indexes = unit.items.map((_, i) => i).filter(i =>
      accepted.get(i) !== JSON.stringify(unit.items[i]) || issues.some(x => x.claim === i))
    const subset = { ...unit, items: indexes.map(i => unit.items[i]) }
    const local = issues.map(x => x.claim == null ? x : { ...x, claim: indexes.indexOf(x.claim) })
    const receipt = indexes.length ? await verify(subset, local, round) : { issues: [] }
    unit.q.rounds = [...(unit.q.rounds || []), { round, sources: unit.items.map(r => r.sources.length),
      program: issues.length, verifier: receipt ? receipt.issues.length : null, checked_indexes: indexes }]
    if (!receipt || (prepared.fingerprint && !result)) {
      unit.q.unchecked.push(unit.key)
      const rejected = result || !prepared.fingerprint ? indexes : unit.items.map((_, i) => i)
      unit.items = unit.items.filter((_, i) => !rejected.includes(i))
      return []
    }
    const rejected = receipt.issues.map(x => ({ ...x, claim: indexes[x.claim] }))
    if (round === 1) {
      unit.q.program = issues.length
      unit.q.verifier = receipt.issues.length
      const failures = new Set(issues.concat(rejected).map(x => x.claim))
      unit.items.forEach((item, i) => {
        if (!failures.has(i)) accepted.set(i, JSON.stringify(item))
      })
    }
    return issues.concat(rejected)
  }
  if (!unit.items.length) unit.q.unchecked.push(unit.key)
  const issues = unit.items.length ? await check(1) : []
  if (unit.kind === 'reviews' && unit.items.length) {
    for (const id of unit.targets) {
      if (!unit.items.some(r => r.base_id === id)) issues.push({ claim: null, problem: '漏掉判断 ' + id })
    }
  }
  if (issues.length) {
    const revised = await twice(() => agent(
      `${unit.write()}\n## 你的上一稿\n${numbered(unit)}\n## 核对发现的问题（程序和核验员）\n${JSON.stringify(issues)}\nRevise the draft: correct each issue, keep supported claims unchanged. Return complete JSON.`,
      { agentType: unit.agentType, label: `Revise ${unit.label}`, schema: schemaOf[unit.kind], timeout: TIMEOUT.write },
    ).catch(() => null))
    const items = itemsOf(unit, revised)
    if (items) { unit.items = items; normalize(); unit.q.revised = true }
    const failing = items && items.length ? await check(2) : issues
    unit.q.uncovered = failing.filter(x => x.claim === null).map(x => x.problem)
    unit.items = unit.items.filter((item, index) => {
      const bad = failing.filter(x => x.claim === index)
      if (!bad.length) return true
      unit.q.removed.push({ section: unit.key, ...(item.base_id ? { base_id: item.base_id } : {}),
        text: String(item[unit.field] || '').slice(0, 200), reason: bad.map(x => x.problem).join('；') })
      return false
    })
  }
  coverReviews(unit)
  if (!unit.q.unchecked.length) await finish(unit)
}
phase('Check and verify')
await parallel(units.map(unit => () => processUnit(unit)))

// The record of what the checks found and did, across this run and any it resumed.
const quality = {
  schedule: units.map(u => ({ section: u.key, role: u.agentType, brief_chars: u.brief.length, original: u.q.original || 0, rounds: u.q.rounds || [],
    reason: u.restored ? '恢复' : u.key === 'business' ? (reuse.reason || "重新分析") : '适用分析' })),
  fingerprint: prepared.fingerprint || null,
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
const prior = units.every(u => u.finished) ? await stageOf('editor') : null
const editorStage = prior && prior.listing === listing ? prior : null
const edited = editorStage ? editorStage.edited : await twice(() => agent(
  `${common}\n${envelope(
    'Read the whole research below as its editor. (1) List sentences that repeat another (keep the better-sourced one) and sentences that contradict another (keep the one the evidence supports better) in drop with kind "duplicate" or "conflict", by their ref such as "trends:3". (2) List core judgments (J1...) or reviews (by base_id) that the analysis does not support or contradicts, in judgment_conflicts. When a narrow correction is possible, include replacement with the corrected statement and sources (for reviews: verdict, reason, proposed_statement, sources). Do not invent evidence. (3) Write a 3-5 sentence executive summary that only restates what the analysis and judgments already say, each sentence citing the same source IDs that the claims it rests on cite. Prefer a concise standalone claim copied exactly, including its sources in order, where this reads naturally.' + (prepared.focus ? ` (4) In focus, answer the research focus "${prepared.focus}" in one or two cited sentences, from the analysis only.` : ''),
    '{"summary": [{"text", "sources"}], "focus": [{"text", "sources"}], "drop": [{"ref", "kind", "reason"}], "judgment_conflicts": [{"id", "reason"}]}',
    '摘要不引入新事实；删除建议必须说明理由',
  )}\n## 全文\n${listing}\n${CITE}`,
  { agentType: 'research-editor', label: 'Editor', schema: EDIT, timeout: TIMEOUT.edit },
).catch(() => null))

const analysis = finalDraft.analysis
const editor = { drop: [], judgment_conflicts: [], ran: Boolean(edited) }
if (edited) {
  const dropRefs = new Set()
  for (const item of edited.drop || []) {
    const [section, index] = String(item.ref || '').split(':')
    if (analysis[section] && analysis[section][Number(index)]) {
      dropRefs.add(`${section}:${Number(index)}`)
      editor.drop.push({ section, ...(item.kind === "conflict" ? { kind: "conflict" } : {}), text: String(analysis[section][Number(index)].text || '').slice(0, 200), reason: String(item.reason || '') })
    }
  }
  for (const section of Object.keys(analysis)) analysis[section] = analysis[section].filter((_, i) => !dropRefs.has(`${section}:${i}`))
  const conflicts = new Set((edited.judgment_conflicts || []).map(c => c.id))
  // Check only proposed corrections, in their original evidence context.
  // The editor cannot certify its own replacement.
  const corrections = []
  for (const conflict of edited.judgment_conflicts || []) {
    const { id, replacement } = conflict
    if (!replacement || !validCitations(replacement) || !replacement.sources.length) continue
    const unit = units.find(u => u.kind === 'judgments' || (u.targets || []).includes(id))
    if (!unit) continue
    const review = unit.kind === 'reviews'
    const kind = review ? 'reviews' : 'candidates'
    const rows = finalDraft.judgments[kind]
    const index = rows.findIndex((r, i) => review ? r.base_id === id : 'J' + (i + 1) === id)
    if (index < 0 || corrections.some(c => c.id === id)) continue
    if (review && (!['support', 'mixed', 'weaken', 'insufficient'].includes(replacement.verdict) ||
        !replacement.reason || !replacement.proposed_statement)) continue
    if (!review && !replacement.statement) continue
    const item = review ? { ...replacement, base_id: id } : { statement: replacement.statement, sources: replacement.sources }
    corrections.push({ id, item, rows, index, kind, unit, reason: conflict.reason })
  }
  editor.corrected = []
  await parallel(corrections.map(({ id, item, rows, index, kind, unit, reason }) => async () => {
    const check = await research('check', { unit: 'correction' + id, judgments: { [kind]: [item] } })
    const result = check.judgments[kind]
    if (!result || result.issues.length) return
    const brief = unit.brief + '\nResolve this conflict: ' + reason + '\nRetained analysis:\n' + JSON.stringify(analysis)
    const receipt = await verify({ label: 'Correction ' + id, brief, items: [item] }, [], 1)
    if (receipt && receipt.pass) {
      rows[index] = item
      conflicts.delete(id)
      editor.corrected.push(id)
    }
  }))
  editor.corrected.sort()
  finalDraft.judgments.candidates = finalDraft.judgments.candidates.filter((_, i) => {
    if (!conflicts.has('J' + (i + 1))) return true
    if (!quality.unchecked.includes('judgments')) quality.unchecked.push('judgments')
    return false
  })
  for (const review of finalDraft.judgments.reviews) {
    if (!conflicts.has(review.base_id)) continue
    review.verdict = 'insufficient'
    review.reason = '复核与正文存在冲突，原判断保持不变。'
    review.sources = []
    delete review.proposed_statement
  }
  if (!editorStage && ((edited.summary || []).length || (edited.focus || []).length)) {
    const items = [...(edited.summary || []), ...(edited.focus || [])]
      .map(item => validCitations(item) ? item : { ...item, sources: [] })
    const n = (edited.summary || []).length
    const program = await research('check', { unit: 'summary', analysis: { summary: items } })
    const section = program.sections && program.sections.summary
    const issues = (section && section.issues) || []
    // Direct extracts already have a receipt. A focus answer also has to
    // answer the user's question, even when it quotes a retained sentence.
    const retained = Object.values(analysis).flat()
    const indexes = items.map((_, i) => i).filter(i => i >= n || !retained.some(row =>
      row.text === items[i].text && JSON.stringify(row.sources) === JSON.stringify(items[i].sources)))
    const unit = {
      label: 'Executive summary', items: indexes.map(i => items[i]),
      brief: 'Only restate these retained claims. Reject new facts or missing citations.\n' +
        (prepared.focus ? 'Research focus: ' + prepared.focus + '\n' : '') + JSON.stringify(finalDraft),
    }
    const local = issues.filter(x => indexes.includes(x.claim)).map(x => ({ ...x, claim: indexes.indexOf(x.claim) }))
    const receipt = indexes.length ? await verify(unit, local, 1) : { issues: [] }
    const failures = issues.slice()
    if (receipt) failures.push(...receipt.issues.map(x => ({ ...x, claim: indexes[x.claim] })))
    else indexes.forEach(claim => failures.push({ claim, problem: '核验员未返回有效回执' }))
    items.forEach((item, claim) => {
      if (!item.sources.length || (prepared.fingerprint && !section)) failures.push({ claim, problem: '缺少引用或程序回执' })
    })
    const bad = new Set(failures.map(x => x.claim))
    editor.checked_indexes = indexes
    for (const index of bad) {
      if (!items[index]) continue
      const section = index < n ? 'summary' : 'focus'
      quality.removed.push({ section, text: String(items[index].text).slice(0, 200),
        reason: failures.filter(x => x.claim === index).map(x => x.problem).join('；') })
    }
    edited.summary = items.slice(0, n).filter((_, i) => !bad.has(i))
    edited.focus = items.slice(n).filter((_, i) => !bad.has(n + i))
  }
  if (prepared.fingerprint && !(edited.summary || []).length && !quality.unchecked.includes('summary')) quality.unchecked.push('summary')
  if (prepared.focus && !(edited.focus || []).length) quality.unchecked.push('focus')
  if (!editorStage && !quality.unchecked.length && !quality.removed.length && !corrections.length) await save('editor', { edited, listing })
  if (Array.isArray(edited.summary) && edited.summary.length) analysis.summary = edited.summary
  if (Array.isArray(edited.focus) && edited.focus.length) analysis.focus = edited.focus
  editor.judgment_conflicts = (edited.judgment_conflicts || []).map((c) => ({ id: String(c.id || ''), reason: String(c.reason || '') }))
} else {
  quality.unchecked.push('editor')
}
quality.editor = editor
quality.verified = Object.fromEntries(Object.entries(analysis).map(([section, rows]) => [section, rows.map(r => [r.text, r.sources])]))
quality.verified.candidates = finalDraft.judgments.candidates.map(r => [r.statement, r.sources])
quality.verified.reviews = finalDraft.judgments.reviews.filter(r => r.sources && r.sources.length).map(r => [r.base_id, r.reason, ['mixed', 'weaken'].includes(r.verdict) ? (r.proposed_statement || null) : null, r.sources])
quality.pending_reviews = finalDraft.judgments.reviews.filter(r => !r.sources || !r.sources.length).map(r => r.base_id)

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
  delivery: sealed.delivery,
  comparison: prepared.comparison,
  peers: prepared.peers,
  timings_s: { collect: collected.wall_s, prepare: prepared.wall_s, finalize: sealed.wall_s, analysts: agentSeconds },
  next: 'Report to the user from this result alone, then end the turn. Do not open, re-check or extend the research files: the result card check is the verification.',
}
