export const meta = { name: 'research-question', description: 'Answer a follow-up question on a delivered company research from its own folder: the program picks the evidence, the SEC analyst writes a cited answer, the program and a verifier check it, the analyst revises once, and what still fails is marked unverified' }

// Dispatches, receipts, revisions and the check-verify-revise loop are the
// shared library's (workflows/_lib/gate.js, the global `gate`).
const { roleOf, attempt } = gate
const ANSWER = gate.claimsSchema(8)
const CITE = 'Write in Simplified Chinese for an investor: plain sentences, amounts in 亿 of the reporting currency the brief names (亿美元 for USD) or %, never an ID, file name or JSON field name inside the text (IDs go only in sources). Cite only IDs in the material above. You may also write a short ID in braces inside the sentence, such as {fact:revenue:FY2025Q3}, and the program puts in the exact figure and its source. You have no tools and cannot open files: everything you may use is in this message. Every number must come from a cited source. Use only the research folder: no web, no new data, no figures after the research cutoff. ' + gate.VIEW + ' ' + gate.CALC + ' What the material cannot answer goes in open_questions, and what evidence would settle it in needs; do not guess and do not write an uncited claim.'

const question = String((typeof args !== 'undefined' && args && args.question) || '').trim()
if (!question) throw new Error('research-question 需要参数 question（要追问的问题）')

phase('Gather evidence')
const { qid } = await research('ask', { question })
const brief = (await research('answer_brief', { qid })).text
const task = `${brief}\n${gate.taskNote({
  goal: `回答追问「${question}」`,
  inputs: '上面的研究简报和相关申报段落（研究文件夹 research/）',
  deliverable: '{"status", "claims": [{"text", "sources", "view"?, "calc"?}], "open_questions", "needs"}，2–6 句',
  acceptance: '直接回答问题；每个数字和判断都有引用；问“为什么”“怎么看”时，给出分析句，不只列数字',
})}\n${CITE}\nReturn {"status": "done", "claims": [{"text": "...", "sources": ["..."]}], "open_questions": [], "needs": []}.`

phase('Write answer')
const draft = await attempt(task, roleOf('sec-analyst', { label: 'Answer', schema: ANSWER, timeout: 240 }))
if (!draft.ok) throw new Error(`回答没有写出来：分析员没有给出可用的回复（${draft.reason}）`)
const unit = {
  key: 'answer', label: 'answer', items: draft.value.claims || [], max: 8,
  needs: draft.value.needs || [],
  evidence: brief,
  write: () => task,
  writer: { agentType: 'sec-analyst', timeout: 240 },
  verifier: { timeout: 150, essential: true },
  verifyAsk: `Check the answer to the follow-up question 「${question}」 below sentence by sentence: does each cited paragraph or value really support it; does it go beyond the evidence; do its numbers agree with the material above; and, as a whole, does it answer the question? The program has already found the problems listed; confirm or add to them.`,
  check: (items) => research('check_answer', { qid, claims: items }),
  lookup: async (u) => {
    if (!u.needs.length) return null
    const extra = await research('supplement', { task: qid, needs: u.needs.slice(0, 6) }).catch(() => null)
    return extra && extra.paragraphs ? extra : null
  },
}

phase('Check')
// No sentence at all is an answer too: the material does not cover the question.
if (unit.items.length) {
  await gate.verified(unit)
  if (unit.q.rounds[0].verifier === null) throw new Error('核验回执无效，未交付未经核验的草稿')
} else unit.q = gate.freshRecord()
const unverified = unit.q.removed.map((r) => r.text)
const open = [...(draft.value.open_questions || []), ...(unit.q.notes || [])]

phase('Answer')
const answer = await research('answer', { qid, claims: unit.items, notes: { checked: true, unverified, open: draft.value.open_questions || [] } })
return {
  how_to_report: gate.HOW_TO_REPORT,
  qid,
  question,
  answer: answer.markdown,
  claims: answer.claims,
  unverified,
  checked: true,
  first_issues: unit.q.program + unit.q.verifier,
  autofixed: unit.q.autofixed.length + unit.q.expanded,
  open_issues: open,
  file: `answers/${qid}/answer.md`,
}
