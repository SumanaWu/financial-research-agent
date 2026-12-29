export const meta = { name: 'research-memo', description: 'Write a 2–3 page investment memo from a delivered research folder: the equity analyst drafts it with a handoff note, the program and a verifier check every number and citation, the analyst revises once, unverified sentences are removed and listed, and the program lays it out as Word or PDF with numbered sources and a check note, sealed into the manifest' }

// Dispatches, receipts, revisions and the check-verify-revise loop are the
// shared library's (workflows/_lib/gate.js, the global `gate`).
const { roleOf, attempt, strings } = gate
// The last three fields are the handoff note for the verifier: overall view,
// key arguments, doubts.
const MEMO = gate.claimsSchema(40, ['section', 'text', 'sources'], { title: { type: 'string' }, stance: { type: 'string' }, key_points: strings(5), uncertain: strings(5) })
MEMO.required.push('stance')
const SECTIONS = [
  ['thesis', '投资要点', '一段话说清楚结论和最重要的 2–3 个理由'],
  ['business', '业务与增长', '收入从哪里来、增长靠什么、哪里在放缓'],
  ['financials', '财务与现金流', '利润率、现金流、资本回报和资产负债表'],
  ['valuation', '估值', '当前估值水平和同业比较；没有估值数据就写明'],
  ['risks', '主要风险', '最可能让结论出错的 2–4 个风险'],
  ['watch', '接下来跟踪什么', '下一次申报要看的指标或事件'],
]
const RULES = 'Write in Simplified Chinese for an investment committee: plain sentences, amounts in 亿 of the reporting currency the brief names (亿美元 for USD) or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Every sentence is one claim with its section key and the IDs that support it; cite only IDs in the brief above. You may also write a short ID in braces inside the sentence, such as {fact:revenue:FY2025Q3}, and the program puts in the exact figure and its source. You have no tools and cannot open files: everything you may use is in this message. Every number must come from a cited source. ' + gate.VIEW + ' ' + gate.CALC + ' A memo argues a case: thesis, risks and watch need such readings, not only facts. Use only the research folder: no web search, no new data, no figures after the research cutoff. Do not repeat sentences the brief lists as removed. Keep the whole memo to 2–3 pages (about 1,500 to 4,500 characters).'

const format = String((typeof args !== 'undefined' && args && args.format) || '')
if (format !== 'docx' && format !== 'pdf') throw new Error('research-memo 需要参数 format：docx 或 pdf')

phase('Gather')
const prepared = await research('memo_brief', {})
if (prepared.reusable && !args.rewrite) return await research('convert_memo', { format })
if (!prepared.claims) throw new Error('这份研究还没有交付报告，不能写备忘录')
const brief = (await research('memo_text', {})).text
const outline = SECTIONS.map(([key, title, ask]) => `${key}（${title}）：${ask}`).join('；')
const task = `${brief}\n${gate.taskNote({
  goal: `根据上面的研究写一份 2–3 页的投资备忘录。章节（section 键）：${outline}`,
  inputs: '研究简报、已交付报告的内容和核心判断（研究文件夹 research/）',
  deliverable: '{"status", "title", "claims": [{"section", "text", "sources", "view"?, "calc"?}], "stance", "key_points", "uncertain", "needs"}；stance、key_points、uncertain 是给核对员的交接单：你的总体看法、最关键的论据、你自己没把握的地方；needs 是写不出来是因为缺了什么证据',
  acceptance: 'thesis、business、financials、risks 四节必须有；每个数字和判断都有引用；结论和已交付报告一致',
})}\n${RULES}\nReturn {"status": "done", "title": "...", "claims": [{"section": "thesis", "text": "...", "sources": ["..."]}], "stance": "...", "key_points": [], "uncertain": [], "needs": []}.`

phase('Write memo')
const draft = await attempt(task, roleOf('equity-analyst', { label: 'Memo draft', schema: MEMO, timeout: 420 }))
if (!draft.ok || !(draft.value.claims || []).length) throw new Error(`备忘录没有写出来：分析员没有给出可用的回复（${draft.reason || '没有内容'}）`)
let title = draft.value.title || ''
const handoff = { stance: draft.value.stance || '', key_points: draft.value.key_points || [], uncertain: draft.value.uncertain || [] }
await research('save', { key: 'memo-handoff', data: handoff })

phase('Check')
const unit = {
  key: 'memo', label: 'memo', items: draft.value.claims, max: 40,
  needs: draft.value.needs || [],
  evidence: brief,
  write: () => task,
  writer: { agentType: 'equity-analyst', timeout: 420 },
  verifier: { timeout: 240, essential: true },
  verifyAsk: 'Check the investment memo below sentence by sentence: does each cited paragraph or value really support it; do its numbers agree with the material above; does any sentence go beyond the evidence; do its conclusions agree with the delivered report and the core judgments? The program has already found the problems listed; confirm or add to them. Problems of the whole memo are a missing section, its length, or a conclusion at odds with the report.',
  verifyContext: `## 分析员的交接单\n${JSON.stringify(handoff)}`,
  fields: '"section", "text", "sources", "view"?, "calc"?',
  // A corrected sentence stays in its section unless the fix names another.
  keep: (before, after) => ({ section: after.section || before.section }),
  check: (items) => research('check_memo', { title, claims: items }),
  lookup: async (u) => {
    if (!u.needs.length) return null
    const extra = await research('supplement', { task: 'memo', needs: u.needs.slice(0, 6) }).catch(() => null)
    return extra && extra.paragraphs ? extra : null
  },
  onRevision: (reply) => { if (reply && typeof reply.title === 'string' && reply.title.trim()) title = reply.title },
}
await gate.verified(unit)
if (unit.q.rounds[0].verifier === null) throw new Error('核验回执无效，未交付未经核验的草稿')
if (!unit.items.length) throw new Error('备忘录的句子都没有通过核对，没有生成文件')
const unverified = unit.q.removed.map((r) => r.text)
const firstIssues = unit.q.program + unit.q.verifier

phase('Lay out')
const memo = await research('memo', { title, claims: unit.items, format, notes: { checked: true, unverified, first_issues: firstIssues } })
return {
  file: memo.file,
  title: memo.title,
  sections: memo.sections,
  claims: memo.claims,
  numbers: memo.numbers,
  unverified,
  checked: true,
  first_issues: firstIssues,
  autofixed: unit.q.autofixed.length + unit.q.expanded,
  open_issues: [...(unit.q.uncovered || []), ...(unit.q.notes || [])],
  handoff,
  sealed: memo.sealed,
}
