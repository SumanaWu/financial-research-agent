export const meta = { name: 'research-memo', description: 'Write a 2–3 page investment memo from a delivered research folder: the equity analyst drafts it with a handoff note, the program and a verifier check every number and citation, the analyst revises once, unverified sentences are removed and listed, and the program lays it out as Word or PDF with numbered sources and a check note, sealed into the manifest' }

const MEMO = {
  type: 'object',
  properties: {
    status: { type: 'string', enum: ['done', 'partial', 'blocked'] },
    title: { type: 'string' },
    claims: { type: 'array', maxItems: 40, items: { type: 'object', required: ['section', 'text', 'sources'] } },
    // The handoff note for the verifier: overall view, key arguments, doubts.
    stance: { type: 'string' },
    key_points: { type: 'array', maxItems: 5, items: { type: 'string' } },
    uncertain: { type: 'array', maxItems: 5, items: { type: 'string' } },
  },
  required: ['status', 'claims', 'stance'],
}
const VERDICT = {
  type: 'object',
  properties: {
    results: { type: 'array', maxItems: 30, items: { type: 'object', required: ['claim', 'ok'] } },
    issues: { type: 'array', maxItems: 10, items: { type: 'object', required: ['problem'] } },
  },
  required: ['results'],
}
const TIMEOUT = { write: 420, verify: 240 }
const SECTIONS = [
  ['thesis', '投资要点', '一段话说清楚结论和最重要的 2–3 个理由'],
  ['business', '业务与增长', '收入从哪里来、增长靠什么、哪里在放缓'],
  ['financials', '财务与现金流', '利润率、现金流、资本回报和资产负债表'],
  ['valuation', '估值', '当前估值水平和同业比较；没有估值数据就写明'],
  ['risks', '主要风险', '最可能让结论出错的 2–4 个风险'],
  ['watch', '接下来跟踪什么', '下一次申报要看的指标或事件'],
]
const RULES = 'Write in Simplified Chinese for an investment committee: plain sentences, figures in 亿美元 or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Every sentence is one claim with its section key and the IDs that support it; cite only IDs in the brief above. You have no tools and cannot open files: everything you may use is in this message. Every number must come from a cited source. Use only the research folder: no web search, no new data, no figures after the research cutoff. Do not repeat sentences the brief lists as removed. Keep the whole memo to 2–3 pages (about 1,500 to 4,500 characters).'

const format = String((typeof args !== 'undefined' && args && args.format) || '')
if (format !== 'docx' && format !== 'pdf') throw new Error('research-memo 需要参数 format：docx 或 pdf')

// Shared with the other research workflows: who stands in for a role that is
// switched off (never the writer for the verifier), receipts whose small
// shape errors are corrected instead of re-dispatched (a whole-memo issue such
// as a missing section has claim null), revisions that return only their
// changes, and citations the program corrects itself.
const FALLBACK = { 'equity-analyst': ['sec-analyst'], verifier: ['research-editor'] }
const roleOf = (agentType, opts) => ({ agentType, fallback: FALLBACK[agentType] || [], closed: true, ...opts })
// A remark the verifier itself marks as not failing the sentence is not an issue.
const remarkOnly = (x) => x.blocking === false || /不影响(通过|结论|核对)|non-blocking/i.test(String(x.problem))
// One verdict per sentence sent. Small shape errors are read leniently; a
// sentence the verifier left out is not passed (it counts as an issue).
const receiptOf = (reply, count) => {
  if (!reply || !Array.isArray(reply.results)) return null
  const verdicts = new Map()
  for (const row of reply.results) {
    if (!row || typeof row !== 'object') continue
    const claim = Number(row.claim)
    if (!Number.isInteger(claim) || claim < 0 || claim >= count) continue
    const ok = row.ok === true || String(row.ok) === 'true' || (row.ok === false && remarkOnly(row))
    const problem = String(row.problem || '').trim() || '核验员判定这句没有被证据支撑'
    const before = verdicts.get(claim)
    if (before && before.ok !== ok) verdicts.set(claim, { ok: false, problem: before.ok ? problem : before.problem })
    else if (!before) verdicts.set(claim, { ok, problem })
  }
  const issues = []
  for (let i = 0; i < count; i++) {
    const v = verdicts.get(i)
    if (!v) issues.push({ claim: i, problem: '核验员没有给出结论' })
    else if (!v.ok) issues.push({ claim: i, problem: v.problem })
  }
  for (const x of Array.isArray(reply.issues) ? reply.issues : []) {
    if (x && typeof x === 'object' && String(x.problem || '').trim() && !remarkOnly(x)) issues.push({ claim: null, problem: String(x.problem) })
  }
  return { pass: issues.length === 0, issues }
}
const FIXES = { type: 'object', properties: { title: { type: 'string' }, fixes: { type: 'array', maxItems: 40, items: { type: 'object' } } }, required: ['fixes'] }
const FIELDS = '"section", "text", "sources"'
const REVISE = `## 修改任务（以此为准：只交回改动，不要重交整稿）\nFix exactly what the problems above name (correct the number or citation, narrow the sentence, add a missing section, shorten, or delete), under the same rules. Return {"fixes": [...]} (and "title" only if it must change), one entry per change:\n- {"index": n, ${FIELDS}} replaces sentence n with its corrected version;\n- {"index": n, "drop": true} deletes sentence n;\n- {"index": null, ${FIELDS}} adds what a problem without a sentence number says is missing.\nSentences you do not list stay exactly as they are.\nWork only from the material in this message. When the evidence for a fix is not there, drop the sentence or leave the missing item out.`
const applyFixes = (claims, reply) => {
  if (!reply || !Array.isArray(reply.fixes)) return null
  const items = claims.slice(), dropped = new Set(), added = []
  for (const fix of reply.fixes) {
    if (!fix || typeof fix !== 'object') continue
    const { index, drop, ...item } = fix
    const at = Number.isInteger(index) && index >= 0 && index < items.length ? index : null
    if (drop === true) { if (at !== null) dropped.add(at); continue }
    if (typeof item.text !== 'string' || !item.text.trim() || !Array.isArray(item.sources)) continue
    if (at !== null) items[at] = { section: items[at].section, ...item }
    else added.push(item)
  }
  return items.filter((_, i) => !dropped.has(i)).concat(added)
}
const autofixed = []
const withFixes = (claims, fixes) => {
  const out = claims.slice()
  for (const fix of fixes || []) {
    if (!out[fix.claim]) continue
    out[fix.claim] = { ...out[fix.claim], sources: fix.sources }
    autofixed.push(fix.replaced)
  }
  return out
}

phase('Gather')
const prepared = await research('memo_brief', {})
if (prepared.reusable && !args.rewrite) return await research('convert_memo', { format })
if (!prepared.claims) throw new Error('这份研究还没有交付报告，不能写备忘录')
const brief = (await research('memo_text', {})).text
const twice = async (run) => { const first = await run(); return first || run() }
const outline = SECTIONS.map(([key, title, ask]) => `- ${key}（${title}）：${ask}`).join('\n')
const task = `${brief}\n## 任务单\n- 目标：根据上面的研究写一份 2–3 页的投资备忘录\n- 输入：研究简报、已交付报告的内容和核心判断（研究文件夹 research/）\n- 范围：只用本消息里的材料（没有工具，不能打开文件），不联网\n- 章节（section 键）：\n${outline}\n- 交付：{"status", "title", "claims": [{"section", "text", "sources"}], "stance", "key_points", "uncertain"}；后三项是给核对员的交接单：你的总体看法、最关键的论据、你自己没把握的地方\n- 验收：thesis、business、financials、risks 四节必须有；每个数字和判断都有引用；结论和已交付报告一致\n${RULES}\nReturn {"status": "done", "title": "...", "claims": [{"section": "thesis", "text": "...", "sources": ["..."]}], "stance": "...", "key_points": [], "uncertain": []}.`

phase('Write memo')
const draft = await twice(() => agent(task, roleOf('equity-analyst', { label: 'Memo draft', schema: MEMO, timeout: TIMEOUT.write })).catch(() => null))
if (!draft) throw new Error('备忘录没有写出来：分析员两次都失败了')
let title = draft.title || ''
let claims = draft.claims || []
const handoff = { stance: draft.stance || '', key_points: draft.key_points || [], uncertain: draft.uncertain || [] }
await research('save', { key: 'memo-handoff', data: handoff })
const numbered = (items) => items.map((c, i) => `${i}. ${JSON.stringify(c)}`).join('\n')
const verify = (items, issues, round) => twice(() => agent(
  `${brief}\n## 任务单\n- 目标：逐句核对下面这份投资备忘录：引用的段落或数值是否真的支撑这句话；数字是否与简报一致；有没有超出证据的推断；结论是否和已交付报告、核心判断一致。程序已经找到的问题列在下面，确认或补充。\n- 交付：{"results": [{"claim": <序号>, "ok", "problem"}], "issues": [{"problem"}]}\n- 验收：每句恰好一个结论；只核事实、引用和一致性，不通过的写出依据\n## 分析员的交接单\n${JSON.stringify(handoff)}\n## 备忘录（第 ${round} 稿${round > 1 ? '，只列改过的句子' : ''}）\n${numbered(items)}\n## 程序发现的问题\n${JSON.stringify(issues)}\nReturn {"results": [{"claim": 0, "ok": true, "problem": ""}, ...], "issues": []}: one result for every sentence above, in order; "issues" holds only problems of the whole (a missing section, length, a conclusion at odds with the report). List as not ok only problems that make a sentence wrong.`,
  roleOf('verifier', { label: `Verify memo${round > 1 ? ' (revised)' : ''}`, schema: VERDICT, timeout: TIMEOUT.verify, essential: true }),
).then(reply => receiptOf(reply, items.length)).catch(() => null))

phase('Check')
const first = await research('check_memo', { title, claims })
claims = withFixes(claims, first.fixes)
const verdict = await verify(claims, first.issues, 1)
if (!verdict) throw new Error('核验回执无效，未交付未经核验的草稿')
const issues = first.issues.concat(verdict.issues.map((v) => ({ claim: v.claim, problem: v.problem, fix: v.fix || '', by: 'verifier' })))
// First-round receipts are kept by content: a sentence that passed and comes
// back unchanged is not checked again, one that failed and comes back
// unchanged is not delivered.
const passed = new Set(), failedBefore = new Set()
const failing = new Set(issues.map(x => x.claim))
claims.forEach((c, i) => (failing.has(i) ? failedBefore : passed).add(JSON.stringify(c)))
const checked = true
const unverified = []
const open = []
if (issues.length) {
  phase('Revise')
  let newTitle = null
  const revised = await twice(() => agent(
    `${task}\n## 你的上一稿\n${numbered(claims)}\n## 核对发现的问题\n${JSON.stringify(issues)}\n${REVISE}`,
    roleOf('equity-analyst', { label: 'Revise memo', schema: FIXES, timeout: TIMEOUT.write }),
  ).catch(() => null).then(reply => {
    const items = applyFixes(claims, reply)
    if (items && typeof reply.title === 'string' && reply.title.trim()) newTitle = reply.title
    return items
  }))
  if (revised && revised.length) {
    claims = revised
    title = newTitle || title
  }
  const second = await research('check_memo', { title, claims })
  claims = withFixes(claims, second.fixes)
  const drop = new Set(second.issues.map((x) => x.claim).filter((c) => Number.isInteger(c)))
  for (const x of second.issues) if (x.claim === null) open.push(x.problem)
  claims.forEach((c, i) => { if (failedBefore.has(JSON.stringify(c))) drop.add(i) })
  const changed = claims.map((_, i) => i).filter(i => !drop.has(i) && !passed.has(JSON.stringify(claims[i])))
  const again = changed.length ? await verify(changed.map(i => claims[i]), [], 2) : { issues: [] }
  if (again) {
    for (const x of again.issues) {
      if (x.claim === null) open.push(x.problem)
      else drop.add(changed[x.claim])
    }
  } else {
    // The second check did not answer: what the first round verified and the
    // revision left alone is still delivered; the changed sentences are not.
    changed.forEach(i => drop.add(i))
  }
  claims.forEach((c, i) => { if (drop.has(i)) unverified.push(String(c.text || '').slice(0, 300)) })
  claims = claims.filter((_, i) => !drop.has(i))
}
if (!claims.length) throw new Error('备忘录的句子都没有通过核对，没有生成文件')

phase('Lay out')
const memo = await research('memo', { title, claims, format, notes: { checked, unverified, first_issues: issues.length } })
return {
  file: memo.file,
  title: memo.title,
  sections: memo.sections,
  claims: memo.claims,
  numbers: memo.numbers,
  unverified,
  checked,
  first_issues: issues.length,
  autofixed: autofixed.length,
  open_issues: open,
  handoff,
  sealed: memo.sealed,
}
