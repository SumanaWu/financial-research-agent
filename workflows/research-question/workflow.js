export const meta = { name: 'research-question', description: 'Answer a follow-up question on a delivered company research from its own folder: the program picks the evidence, the SEC analyst writes a cited answer, the program and a verifier check it, the analyst revises once, and what still fails is marked unverified' }

const ANSWER = {
  type: 'object',
  properties: {
    status: { type: 'string', enum: ['done', 'partial', 'blocked'] },
    claims: { type: 'array', maxItems: 8, items: { type: 'object', required: ['text', 'sources'] } },
    open_questions: { type: 'array', maxItems: 4, items: { type: 'string' } },
  },
  required: ['status', 'claims'],
}
const VERDICT = {
  type: 'object',
  properties: {
    results: { type: 'array', maxItems: 30, items: { type: 'object', required: ['claim', 'ok'] } },
    issues: { type: 'array', maxItems: 10, items: { type: 'object', required: ['problem'] } },
  },
  required: ['results'],
}
const TIMEOUT = { write: 240, verify: 150 }
const CITE = 'Write in Simplified Chinese for an investor: plain sentences, figures in 亿美元 or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Cite only IDs in the brief above. You have no tools and cannot open files: everything you may use is in this message. Every number must come from a cited source. Use only the research folder: no web, no new data, no figures after the research cutoff. If the folder cannot answer part of the question, say so in one claim without sources and list it in open_questions.'

const question = String((typeof args !== 'undefined' && args && args.question) || '').trim()
if (!question) throw new Error('research-question 需要参数 question（要追问的问题）')

// Shared with the other research workflows: who stands in for a role that is
// switched off (never the writer for the verifier), receipts whose small
// shape errors are corrected instead of re-dispatched, revisions that return
// only their changes, and citations the program corrects itself.
const FALLBACK = { 'sec-analyst': ['equity-analyst'], verifier: ['research-editor'] }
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
const FIXES = { type: 'object', properties: { fixes: { type: 'array', maxItems: 12, items: { type: 'object' } } }, required: ['fixes'] }
const FIELDS = '"text", "sources"'
const REVISE = `## 修改任务（以此为准：只交回改动，不要重交整稿）\nFix exactly what the problems above name (correct the number or citation, narrow the sentence, or delete it), under the same rules. Return {"fixes": [...]}, one entry per change:\n- {"index": n, ${FIELDS}} replaces sentence n with its corrected version;\n- {"index": n, "drop": true} deletes sentence n;\n- {"index": null, ${FIELDS}} adds what a problem without a sentence number says is missing.\nSentences you do not list stay exactly as they are.\nWork only from the material in this message. When the evidence for a fix is not there, drop the sentence or leave the missing item out.`
const applyFixes = (claims, reply) => {
  if (!reply || !Array.isArray(reply.fixes)) return null
  const items = claims.slice(), dropped = new Set(), added = []
  for (const fix of reply.fixes) {
    if (!fix || typeof fix !== 'object') continue
    const { index, drop, ...item } = fix
    const at = Number.isInteger(index) && index >= 0 && index < items.length ? index : null
    if (drop === true) { if (at !== null) dropped.add(at); continue }
    if (typeof item.text !== 'string' || !item.text.trim() || !Array.isArray(item.sources)) continue
    if (at !== null) items[at] = item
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

phase('Gather evidence')
const asked = await research('ask', { question })
const qid = asked.qid
const brief = (await research('answer_brief', { qid })).text
const twice = async (run) => { const first = await run(); return first || run() }
const task = `${brief}\n## 任务单\n- 目标：回答追问「${question}」\n- 输入：上面的研究简报和相关申报段落（研究文件夹 research/）\n- 范围：只用本消息里的材料（没有工具，不能打开文件），不联网\n- 交付：{"status", "claims": [{"text", "sources"}], "open_questions"}，2–6 句\n- 验收：直接回答问题；每个数字和判断都有引用\n${CITE}\nReturn {"status": "done", "claims": [{"text": "...", "sources": ["..."]}], "open_questions": []}.`

phase('Write answer')
const draft = await twice(() => agent(task, roleOf('sec-analyst', { label: 'Answer', schema: ANSWER, timeout: TIMEOUT.write })).catch(() => null))
if (!draft) throw new Error('回答没有写出来：分析员两次都失败了')
let claims = draft.claims || []
const numbered = (items) => items.map((c, i) => `${i}. ${JSON.stringify(c)}`).join('\n')
const verify = (items, issues, round) => twice(() => agent(
  `${brief}\n## 任务单\n- 目标：逐句核对下面对追问「${question}」的回答：引用的段落或数值是否真的支撑这句话；有没有超出证据的推断；数字是否与简报一致；整体是否回答了问题。程序已经找到的问题列在下面，确认或补充。\n- 交付：{"results": [{"claim": <序号>, "ok", "problem"}], "issues": [{"problem"}]}\n- 验收：每句恰好一个结论；只核事实和引用，不通过的写出依据\n## 回答（第 ${round} 稿${round > 1 ? '，只列改过的句子' : ''}）\n${numbered(items)}\n## 程序发现的问题\n${JSON.stringify(issues)}\nReturn {"results": [{"claim": 0, "ok": true, "problem": ""}, ...], "issues": []}: one result for every sentence above, in order; "issues" holds only problems of the whole (a missing section, length, a conclusion at odds with the report). List as not ok only problems that make a sentence wrong.`,
  roleOf('verifier', { label: `Verify answer${round > 1 ? ' (revised)' : ''}`, schema: VERDICT, timeout: TIMEOUT.verify, essential: true }),
).then(reply => receiptOf(reply, items.length)).catch(() => null))

phase('Check')
const first = await research('check_answer', { qid, claims })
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
  const revised = await twice(() => agent(
    `${task}\n## 你的上一稿\n${numbered(claims)}\n## 核对发现的问题\n${JSON.stringify(issues)}\n${REVISE}`,
    roleOf('sec-analyst', { label: 'Revise answer', schema: FIXES, timeout: TIMEOUT.write }),
  ).catch(() => null).then(reply => applyFixes(claims, reply)))
  if (revised) claims = revised
  const second = await research('check_answer', { qid, claims })
  claims = withFixes(claims, second.fixes)
  const drop = new Set(second.issues.map((x) => x.claim).filter((c) => Number.isInteger(c)))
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

phase('Answer')
const answer = await research('answer', { qid, claims, notes: { checked, unverified } })
return {
  qid,
  question,
  answer: answer.markdown,
  claims: answer.claims,
  unverified,
  checked,
  first_issues: issues.length,
  autofixed: autofixed.length,
  open_issues: open,
  file: `answers/${qid}/answer.md`,
}
