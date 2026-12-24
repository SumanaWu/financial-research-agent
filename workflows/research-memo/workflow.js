export const meta = { name: 'research-memo', description: 'Write a 2–3 page investment memo from a delivered research folder: the equity analyst writes its parts at the same time (business and financials, valuation, risks), each with a handoff note and checked on its own by the program and a verifier, revised once, unverified sentences removed and listed; the thesis is then written from the sentences that passed and checked too, and the program lays it out as Word or PDF with numbered sources and a check note, sealed into the manifest' }

// Dispatches, receipts, revisions and the check-verify-revise loop are the
// shared library's (workflows/_lib/gate.js, the global `gate`).
const { roleOf, attempt, strings, numbered } = gate
// The last three fields are the handoff note for the verifier: overall view,
// key arguments, doubts.
const MEMO = gate.claimsSchema(16, ['section', 'text', 'sources'], { title: { type: 'string' }, stance: { type: 'string' }, key_points: strings(5), uncertain: strings(5) })
MEMO.required.push('stance')
const SECTIONS = [
  ['thesis', '投资要点', '一段话说清楚结论和最重要的 2–3 个理由'],
  ['business', '业务与增长', '收入从哪里来、增长靠什么、哪里在放缓'],
  ['financials', '财务与现金流', '利润率、现金流、资本回报和资产负债表'],
  ['valuation', '估值', '当前估值水平和同业比较；没有估值数据就写明'],
  ['risks', '主要风险', '最可能让结论出错的 2–4 个风险'],
  ['watch', '接下来跟踪什么', '下一次申报要看的指标或事件'],
]
// Written at the same time; the thesis comes last, from what passed. The keys
// are the parts the program check knows (company_research.memo.PARTS).
const PARTS = [
  { key: 'business', name: '业务与财务', sections: ['business', 'financials'], max: 16, size: '约 900 到 1,800 字' },
  { key: 'valuation', name: '估值', sections: ['valuation'], max: 8, size: '约 250 到 700 字' },
  { key: 'risks', name: '风险与跟踪', sections: ['risks', 'watch'], max: 12, size: '约 500 到 1,100 字' },
]
const THESIS = { key: 'thesis', name: '投资要点', sections: ['thesis'], max: 6, size: '约 200 到 500 字' }
const RULES = 'Write in Simplified Chinese for an investment committee: plain sentences, amounts in 亿 of the reporting currency the brief names (亿美元 for USD) or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Every sentence is one claim with its section key and the IDs that support it; cite only IDs in the brief above. You may also write a short ID in braces inside the sentence, such as {fact:revenue:FY2025Q3}, and the program puts in the exact figure and its source. You have no tools and cannot open files: everything you may use is in this message. Every number must come from a cited source. Use only the research folder: no web search, no new data, no figures after the research cutoff. Do not repeat sentences the brief lists as removed. The whole memo is 2–3 pages, so keep your part to its size.'

const format = String((typeof args !== 'undefined' && args && args.format) || '')
if (format !== 'docx' && format !== 'pdf') throw new Error('research-memo 需要参数 format：docx 或 pdf')

phase('Gather')
const prepared = await research('memo_brief', {})
if (prepared.reusable && !args.rewrite) return await research('convert_memo', { format })
if (!prepared.claims) throw new Error('这份研究还没有交付报告，不能写备忘录')
const brief = (await research('memo_text', {})).text
const taskOf = (part, more = '') => {
  const outline = SECTIONS.filter(([key]) => part.sections.includes(key)).map(([key, title, ask]) => `${key}（${title}）：${ask}`).join('；')
  return `${brief}\n${RULES}\nReturn {"status": "done", "title": "...", "claims": [{"section": "${part.sections[0]}", "text": "...", "sources": ["..."]}], "stance": "...", "key_points": [], "uncertain": [], "needs": []}.\n${gate.taskNote({
    goal: `为一份 2–3 页的投资备忘录写其中的「${part.name}」部分，${part.size}。只写这些章节（section 键）：${outline}。其他章节由别人同时在写，不要写`,
    inputs: '研究简报、已交付报告的内容和核心判断（研究文件夹 research/）',
    deliverable: '{"status", "title", "claims": [{"section", "text", "sources"}], "stance", "key_points", "uncertain", "needs"}；stance、key_points、uncertain 是给核对员的交接单：你对这部分的看法、最关键的论据、你自己没把握的地方；needs 是写不出来是因为缺了什么证据',
    acceptance: '每个数字和判断都有引用；结论和已交付报告一致',
  })}${more}`
}

let title = ''
const handoff = { stance: '', key_points: [], uncertain: [] }
// One part, written and taken through the quality gate. Nothing of a part
// that was not written or could not be checked is delivered.
const write = async (part, more = '') => {
  const task = taskOf(part, more)
  const draft = await attempt(task, roleOf('equity-analyst', { label: `Memo: ${part.key}`, schema: MEMO, timeout: 300 }))
  if (!draft.ok || !(draft.value.claims || []).length) {
    log(`备忘录的「${part.name}」没有写出来（${draft.reason || '没有内容'}）`)
    return { part, items: [], q: gate.freshRecord(), written: false }
  }
  const note = { stance: draft.value.stance || '', key_points: draft.value.key_points || [], uncertain: draft.value.uncertain || [] }
  if (part === THESIS) { title = draft.value.title || ''; handoff.stance = note.stance; handoff.key_points = note.key_points }
  handoff.uncertain.push(...note.uncertain)
  const unit = {
    part, written: true, key: part.key, label: `memo ${part.key}`, items: draft.value.claims, max: part.max,
    needs: draft.value.needs || [],
    evidence: brief,
    write: () => task,
    writer: { agentType: 'equity-analyst', timeout: 240 },
    verifier: { timeout: 200, essential: true },
    verifyAsk: `Check the part "${part.name}" of an investment memo below sentence by sentence: does each cited paragraph or value really support it; do its numbers agree with the material above; does any sentence go beyond the evidence; do its conclusions agree with the delivered report and the core judgments? The program has already found the problems listed; confirm or add to them. The memo's other parts are written and checked apart: that they are not here is not a problem.`,
    verifyContext: `${more}\n## 分析员的交接单\n${JSON.stringify(note)}`,
    fields: '"section", "text", "sources"',
    // A corrected sentence stays in its section unless the fix names another.
    keep: (before, after) => ({ section: after.section || before.section }),
    check: (items) => research('check_memo', { part: part.key, title, claims: items }),
    lookup: async (u) => {
      if (!u.needs.length) return null
      const extra = await research('supplement', { task: `memo${part.key}`, needs: u.needs.slice(0, 6) }).catch(() => null)
      return extra && extra.paragraphs ? extra : null
    },
    onRevision: (reply) => { if (part === THESIS && reply && typeof reply.title === 'string' && reply.title.trim()) title = reply.title },
  }
  return await gate.verified(unit)
}

phase('Write memo')
const body = await parallel(PARTS.map((part) => () => write(part)))
const passed = body.flatMap((u) => (u ? u.items : []))
if (!body.some((u) => u && u.written)) throw new Error('备忘录没有写出来：分析员没有给出可用的回复')
if (!passed.length) throw new Error('备忘录的句子都没有通过核对，没有生成文件')

// The thesis states only what the checked parts carry.
phase('Write thesis')
const thesis = await write(THESIS, `\n## 其他部分已通过核对的句子（投资要点只能根据它们来写，引用它们的来源）\n${numbered(passed.map((x, i) => [i, x]))}`)
await research('save', { key: 'memo-handoff', data: handoff })

const units = [thesis, ...body.filter(Boolean)]
const claims = units.flatMap((u) => u.items)
const missing = SECTIONS.filter(([key]) => !['valuation', 'watch'].includes(key) && !claims.some((c) => c.section === key)).map(([, name]) => name)
const removed = units.flatMap((u) => u.q.removed)
const unverified = removed.map((r) => r.text)
const sum = (read) => units.reduce((n, u) => n + read(u.q), 0)
const firstIssues = sum((q) => q.program + q.verifier)

phase('Lay out')
const memo = await research('memo', { title, claims, format, notes: { checked: true, unverified, first_issues: firstIssues, missing } })
return {
  file: memo.file,
  title: memo.title,
  sections: memo.sections,
  claims: memo.claims,
  numbers: memo.numbers,
  unverified,
  missing,
  checked: true,
  first_issues: firstIssues,
  autofixed: sum((q) => q.autofixed.length + q.expanded),
  open_issues: units.flatMap((u) => [...(u.q.uncovered || []), ...(u.q.notes || [])]),
  handoff,
  sealed: memo.sealed,
}
