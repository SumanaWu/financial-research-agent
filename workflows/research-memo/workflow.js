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
    pass: { type: 'boolean' },
    issues: { type: 'array', maxItems: 30, items: { type: 'object', required: ['claim', 'problem'] } },
  },
  required: ['pass', 'issues'],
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
const RULES = 'Write in Simplified Chinese for an investment committee: plain sentences, figures in 亿美元 or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Every sentence is one claim with its section key and the IDs that support it; cite only IDs in the brief or that you saw yourself in a file of the research folder. Every number must come from a cited source. Use only the research folder: no web search, no new data, no figures after the research cutoff. Do not repeat sentences the brief lists as removed. Keep the whole memo to 2–3 pages (about 1,500 to 4,500 characters).'

const format = String((typeof args !== 'undefined' && args && args.format) || '')
if (format !== 'docx' && format !== 'pdf') throw new Error('research-memo 需要参数 format：docx 或 pdf')

phase('Gather')
const prepared = await research('memo_brief', {})
if (prepared.reusable && !args.rewrite) return await research('convert_memo', { format })
if (!prepared.claims) throw new Error('这份研究还没有交付报告，不能写备忘录')
const brief = (await research('memo_text', {})).text
const twice = async (run) => { const first = await run(); return first || run() }
const outline = SECTIONS.map(([key, title, ask]) => `- ${key}（${title}）：${ask}`).join('\n')
const task = `${brief}\n## 任务单\n- 目标：根据上面的研究写一份 2–3 页的投资备忘录\n- 输入：研究简报、已交付报告的内容和核心判断（研究文件夹 research/）\n- 范围：只用研究文件夹，不联网，不改文件\n- 章节（section 键）：\n${outline}\n- 交付：{"status", "title", "claims": [{"section", "text", "sources"}], "stance", "key_points", "uncertain"}；后三项是给核对员的交接单：你的总体看法、最关键的论据、你自己没把握的地方\n- 验收：thesis、business、financials、risks 四节必须有；每个数字和判断都有引用；结论和已交付报告一致\n${RULES}\nReturn {"status": "done", "title": "...", "claims": [{"section": "thesis", "text": "...", "sources": ["..."]}], "stance": "...", "key_points": [], "uncertain": []}.`

phase('Write memo')
const draft = await twice(() => agent(task, { agentType: 'equity-analyst', label: 'Memo draft', schema: MEMO, timeout: TIMEOUT.write }))
if (!draft) throw new Error('备忘录没有写出来：分析员两次都失败了')
let title = draft.title || ''
let claims = draft.claims || []
const handoff = { stance: draft.stance || '', key_points: draft.key_points || [], uncertain: draft.uncertain || [] }
await research('save', { key: 'memo-handoff', data: handoff })
const numbered = () => claims.map((c, i) => `${i}. ${JSON.stringify(c)}`).join('\n')
const verify = (issues, round) => twice(() => agent(
  `${brief}\n## 任务单\n- 目标：逐句核对下面这份投资备忘录：引用的段落或数值是否真的支撑这句话；数字是否与简报一致；有没有超出证据的推断；结论是否和已交付报告、核心判断一致。程序已经找到的问题列在下面，确认或补充。\n- 交付：{"pass", "issues": [{"claim": <序号或 null>, "problem", "fix"}]}\n- 验收：只核事实、引用和一致性，每个问题写出依据\n## 分析员的交接单\n${JSON.stringify(handoff)}\n## 备忘录（第 ${round} 稿）\n${numbered()}\n## 程序发现的问题\n${JSON.stringify(issues)}\nReturn {"pass": true|false, "issues": [{"claim": 0, "problem": "...", "fix": "..."}]}.`,
  { agentType: 'verifier', label: `Verify memo${round > 1 ? ' (revised)' : ''}`, schema: VERDICT, timeout: TIMEOUT.verify },
 ).then(receipt => {
  if (!receipt || !Array.isArray(receipt.issues) || receipt.pass !== (receipt.issues.length === 0)) return null
  return receipt.issues.every(x => Number.isInteger(x.claim) && x.claim >= 0 && x.claim < claims.length && String(x.problem || '').trim()) ? receipt : null
}).catch(() => null))

phase('Check')
const first = await research('check_memo', { title, claims })
const verdict = await verify(first.issues, 1)
if (!verdict) throw new Error('核验回执无效，未交付未经核验的草稿')
const issues = first.issues.concat(((verdict && verdict.issues) || []).map((v) => ({ claim: v.claim, problem: v.problem, fix: v.fix || '', by: 'verifier' })))
const checked = true
const unverified = []
if (issues.length) {
  phase('Revise')
  const revised = await twice(() => agent(
    `${task}\n## 你的上一稿\n${numbered()}\n## 核对发现的问题\n${JSON.stringify(issues)}\nFix every problem (correct the number or citation, narrow the sentence, add a missing section, shorten, or delete) and keep sentences without problems. Return the complete memo in the same format.`,
    { agentType: 'equity-analyst', label: 'Revise memo', schema: MEMO, timeout: TIMEOUT.write },
  ))
  if (revised && Array.isArray(revised.claims) && revised.claims.length) {
    claims = revised.claims
    title = revised.title || title
  }
  const second = await research('check_memo', { title, claims })
  const again = await verify(second.issues, 2)
  if (!again) throw new Error('修改稿核验失败，未交付未经核验的草稿')
  const failing = second.issues.concat((again && again.issues) || [])
  const drop = new Set(failing.map((x) => x.claim).filter((c) => Number.isInteger(c)))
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
  handoff,
  sealed: memo.sealed,
}
