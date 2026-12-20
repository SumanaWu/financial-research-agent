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
    pass: { type: 'boolean' },
    issues: { type: 'array', maxItems: 20, items: { type: 'object', required: ['claim', 'problem'] } },
  },
  required: ['pass', 'issues'],
}
const TIMEOUT = { write: 240, verify: 150 }
const CITE = 'Write in Simplified Chinese for an investor: plain sentences, figures in 亿美元 or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Cite only IDs in the brief, or that you saw yourself in a file of the research folder. Every number must come from a cited source. Use only the research folder: no web, no new data, no figures after the research cutoff. If the folder cannot answer part of the question, say so in one claim without sources and list it in open_questions.'

const question = String((typeof args !== 'undefined' && args && args.question) || '').trim()
if (!question) throw new Error('research-question 需要参数 question（要追问的问题）')

phase('Gather evidence')
const asked = await research('ask', { question })
const qid = asked.qid
const brief = (await research('answer_brief', { qid })).text
const twice = async (run) => { const first = await run(); return first || run() }
const task = `${brief}\n## 任务单\n- 目标：回答追问「${question}」\n- 输入：上面的研究简报和相关申报段落（研究文件夹 research/）\n- 范围：只用研究文件夹，不联网，不改文件\n- 交付：{"status", "claims": [{"text", "sources"}], "open_questions"}，2–6 句\n- 验收：直接回答问题；每个数字和判断都有引用\n${CITE}\nReturn {"status": "done", "claims": [{"text": "...", "sources": ["..."]}], "open_questions": []}.`

phase('Write answer')
const draft = await twice(() => agent(task, { agentType: 'sec-analyst', label: 'Answer', schema: ANSWER, timeout: TIMEOUT.write }))
if (!draft) throw new Error('回答没有写出来：分析员两次都失败了')
let claims = draft.claims || []
const numbered = () => claims.map((c, i) => `${i}. ${JSON.stringify(c)}`).join('\n')
const verify = (issues, round) => twice(() => agent(
  `${brief}\n## 任务单\n- 目标：逐句核对下面对追问「${question}」的回答：引用的段落或数值是否真的支撑这句话；有没有超出证据的推断；数字是否与简报一致。程序已经找到的问题列在下面，确认或补充。\n- 交付：{"pass", "issues": [{"claim": <序号>, "problem", "fix"}]}\n- 验收：只核事实和引用，每个问题写出依据\n## 回答（第 ${round} 稿）\n${numbered()}\n## 程序发现的问题\n${JSON.stringify(issues)}\nReturn {"pass": true|false, "issues": [{"claim": 0, "problem": "...", "fix": "..."}]}.`,
  { agentType: 'verifier', label: `Verify answer${round > 1 ? ' (revised)' : ''}`, schema: VERDICT, timeout: TIMEOUT.verify },
 ).then(receipt => {
  if (!receipt || !Array.isArray(receipt.issues) || receipt.pass !== (receipt.issues.length === 0)) return null
  return receipt.issues.every(x => Number.isInteger(x.claim) && x.claim >= 0 && x.claim < claims.length && String(x.problem || '').trim()) ? receipt : null
}).catch(() => null))

phase('Check')
const first = await research('check_answer', { qid, claims })
const verdict = await verify(first.issues, 1)
if (!verdict) throw new Error('核验回执无效，未交付未经核验的草稿')
const issues = first.issues.concat(((verdict && verdict.issues) || []).map((v) => ({ claim: v.claim, problem: v.problem, fix: v.fix || '', by: 'verifier' })))
const checked = true
const unverified = []
if (issues.length) {
  phase('Revise')
  const revised = await twice(() => agent(
    `${task}\n## 你的上一稿\n${numbered()}\n## 核对发现的问题\n${JSON.stringify(issues)}\nFix every problem (correct the number or citation, narrow the sentence, or delete it) and keep sentences without problems. Return the complete answer in the same format.`,
    { agentType: 'sec-analyst', label: 'Revise answer', schema: ANSWER, timeout: TIMEOUT.write },
  ))
  if (revised && Array.isArray(revised.claims)) claims = revised.claims
  const second = await research('check_answer', { qid, claims })
  const again = await verify(second.issues, 2)
  if (!again) throw new Error('修改稿核验失败，未交付未经核验的草稿')
  const failing = second.issues.concat((again && again.issues) || [])
  const drop = new Set(failing.map((x) => x.claim).filter((c) => Number.isInteger(c)))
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
  file: `answers/${qid}/answer.md`,
}
