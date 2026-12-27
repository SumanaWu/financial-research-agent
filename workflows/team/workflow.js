export const meta = {
  name: 'team',
  description: 'Plan a team for a task no workflow covers, run it on a shared board, check and deliver',
}

// The steps are data and run through the same plan.run as a declared workflow
// (workflows/_lib/plan.js), so a plan that worked here can be saved as one.
// The team starts small: the caller's own steps, or a plan of a few, and
// plan.run adds whoever a gap that blocks a step calls for, once. A model plans
// again only when a step failed or the user added something, and nobody is sent
// after gaps a second time.
const BUDGETS = { small: { steps: 3, replans: 0 }, standard: { steps: 4, replans: 1 }, large: { steps: 8, replans: 2 } }
const budget = BUDGETS[args.budget || 'standard']
const MAX_LEFT = 12

const PLAN_SCHEMA = {
  type: 'object',
  properties: {
    approach: { type: 'string' },
    title: { type: 'string' },
    steps: { type: 'array', minItems: 0, maxItems: budget.steps, items: { type: 'object' } },
    writer: { type: 'string' },
    acceptance: gate.strings(8),
  },
  required: ['approach', 'title', 'steps'],
}

const known = await act('capabilities')
const request = () => [
  `## 任务\n${args.goal}`,
  (args.inputs || []).length ? `## 已有材料\n${args.inputs.map((x) => `- ${x}`).join('\n')}` : '',
  (args.constraints || []).length ? `## 限制\n${args.constraints.map((x) => `- ${x}`).join('\n')}` : '',
  args.deliverable ? `## 交付形式\n${args.deliverable}` : '',
  said.length ? `## 用户中途补充的要求（优先满足）\n${said.map((x) => `- ${x}`).join('\n')}` : '',
].filter(Boolean).join('\n\n')

const said = []
const listen = async () => {
  for (const m of await inbox()) said.push(m.text)
}

const RULES = `你负责把任务分成一组步骤，交给程序执行。规则：
- 每一步写成 {"id", "by", "goal", "needs", "deliverable", "acceptance", "optional", "title"}；调用现成流程时用 "with" 传参数。needs 和 acceptance 是字符串列表。
- id 用小写英文；by 只能用下面列出的角色或流程；goal 要让一个看不到其他内容的人也能独立完成：写清公司、期间、单位、口径和要写出的文件。
- 能并行的步骤不要写 needs；needs 只写真正要用到结果的前置步骤。
- 取数、检索的步骤 deliverable 用 "findings"；只根据前面结果做分析的步骤用 "claims"。
- 步骤越少越好，最多 ${budget.steps} 步；同一件事不要派两次；一家公司或一个来源能一步拿全就不要拆。缺什么由程序当场加人补，不必预先安排备用步骤。
- 不要安排汇总、撰写成稿或核验的步骤：程序会在最后自动安排撰写，并逐句核对数字和来源。
- writer 填最后撰写的角色，默认 equity-analyst；acceptance 写成稿必须满足的条件。
- title 用任务的语言，不超过 30 字。`

// One sentence where a list belongs is a list of one; the model need not be
// asked again for that.
const LISTS = ['needs', 'inputs', 'acceptance']
const tidy = (step) => ({
  ...step, optional: step.optional ?? false,
  ...Object.fromEntries(LISTS.filter((k) => typeof step[k] === 'string').map((k) => [k, step[k].trim() ? [step[k]] : []])),
})

const ask = async (label, more) => {
  const base = `${known.text}\n\n${request()}\n\n${RULES}\n${more}\nReturn JSON only.`
  const opts = { ...gate.roleOf('general-purpose', { label, phase: 'Plan' }), schema: PLAN_SCHEMA }
  let prompt = base
  let refused = []
  for (let round = 0; round < 3; round++) {
    // Two plans the program could not run: a stronger model writes the third.
    const reply = await gate.attempt(prompt, round < 2 ? opts : { ...opts, agentType: 'arbiter', fallback: [] })
    if (!reply.ok && refused.length) return { problems: refused }
    if (!reply.ok) return { problems: [`规划没有结果（${reply.reason}）`] }
    const draft = reply.value
    draft.steps = (draft.steps || []).map(tidy)
    if (!draft.steps.length && label !== 'Plan') return draft
    const all = [...steps, ...draft.steps]
    const problems = [
      ...(await act('check_plan', { plan: { steps: all } })).problems,
      ...draft.steps.filter((s) => String(s.by || '').startsWith('action:')).map((s) => `step '${s.id}': 程序动作由程序安排，请改用角色或流程`),
    ]
    if (!problems.length) return draft
    log(`计划有 ${problems.length} 处不能执行，退回修改`)
    prompt = `${base}\n\n你上一次的计划：\n${JSON.stringify(draft.steps)}\n不能执行的原因：\n${problems.map((p) => `- ${p}`).join('\n')}\n请改正后重新给出完整计划。`
    refused = problems
  }
  return { problems: refused }
}

phase('Plan')
let steps = []
await listen()
let made = null
if (args.steps && args.steps.length) {
  const given = args.steps.map(tidy)
  const checked = await act('check_plan', { plan: { steps: given } })
  if (!checked.ok) throw new Error(`steps cannot run: ${checked.problems.join('; ')}`)
  made = { title: '', steps: given, approach: '' }
} else {
  made = await ask('Plan', '')
  if (made.problems) return { status: 'blocked', summary: `没能得到可执行的计划：${made.problems.join('；')}`, gaps: made.problems }
}
steps = made.steps
log(`计划：${steps.map((s) => `${s.title || s.id}（${s.by}）`).join('、')}`)

const topic = args.goal
const results = {}
const round = async (fill) => plan.run({ steps }, args, { results, topic, keep: true, fill })
let state = await round(true)

// What a new plan would have to fix, as one text; '' when there is nothing.
// Needs and conflicts somebody was already sent after are not planned again.
const untried = (list) => list.filter((x) => !state.tried.includes(x)).slice(0, MAX_LEFT)
const broken = () => steps.some((s) => ['failed', 'blocked', 'skipped'].includes(results[s.id].status))
const trouble = () => !broken() ? '' : [
  ...state.gaps.map((g) => `- 缺口：${g}`),
  ...untried(state.needs).map((n) => `- 还缺：${n}`),
  ...untried(state.conflicts).map((c) => `- 来源冲突：${c}`),
].join('\n')
const found = () => new Set(Object.values(results).flatMap((r) => r.entries || [])).size

let replans = 0
let stalled = false
while (replans < budget.replans && !stalled) {
  const before = said.length
  await listen()
  const wrong = trouble()
  if (!wrong && said.length === before) break
  replans += 1
  const more = await ask(`Replan ${replans}`, `## 已经执行的步骤\n${steps.map((s) => `- ${s.id}（${s.by}）：${s.goal || ''} → ${results[s.id].status}`).join('\n')}
## 没有解决的问题
${wrong || '- 用户补充了新的要求'}
只给出还要补做的新步骤（新的 id，可以在 needs 里引用已完成的步骤）。来源冲突时，安排一步去查更权威的原始来源并说明采用哪个。换一个办法，不要原样重做失败的步骤；这些问题如果无法解决或不影响结论，steps 留空。`)
  if (more.problems || !more.steps.length) break
  const had = found()
  steps = [...steps, ...more.steps]
  state = await round(false)
  // A round that found nothing new will not be the one before an answer.
  stalled = found() === had
}
await listen()

// Sources that still disagree after someone was sent to the original: one
// ruling by a third on a stronger model. What it cannot decide stays open, and
// the program prints both versions.
const contested = state.conflicts.filter((c) => /\bb\d+\b/.test(c)).slice(0, 6)
if (contested.length) {
  const about = await act('board_read', { ids: [...new Set(contested.flatMap((c) => c.match(/\bb\d+\b/g)))], limit: 40000 })
  const ruled = about.text ? await gate.attempt(`${about.text}\n\n## 查证后仍不一致\n${contested.map((c, i) => `${i}. ${c}`).join('\n')}\n\n${gate.taskNote({
    goal: '逐条裁定应采用哪一条，或者说明现有材料无法裁定',
    deliverable: '{"rulings": [{"conflict": <index>, "keep": "b编号 或 null", "reject": "b编号 或 null", "why"}]}',
    acceptance: '看来源的性质、口径和期间；口径或期间不同而并不矛盾的，keep 和 reject 都写 null 并在 why 说明；why 不超过两句',
  })}\nReturn JSON only.`, { agentType: 'arbiter', label: 'Arbitrate sources', phase: 'Arbitrate', timeout: 240, schema: { type: 'object', properties: { rulings: gate.list(6, ['conflict', 'why']) }, required: ['rulings'] } }) : { ok: false }
  const rulings = ruled.ok ? ruled.value.rulings.filter((r) => contested[Number(r.conflict)] && String(r.why || '').trim()) : []
  const settled = rulings.filter((r) => about.ids.includes(r.keep) && about.ids.includes(r.reject) && r.keep !== r.reject)
  if (rulings.length) {
    await act('board_post', { step: steps[steps.length - 1].id, author: 'arbiter', findings: rulings.map((r) => ({
      text: settled.includes(r) ? `裁定：采用 ${r.keep}，不采用 ${r.reject}。${r.why}` : `关于来源不一致：${r.why}`,
      sources: settled.includes(r) ? [r.keep] : contested[Number(r.conflict)].match(/\bb\d+\b/g), ...(settled.includes(r) ? { rejects: [r.reject] } : {}),
    })) })
    log(`仲裁：${contested.length} 处来源不一致，裁定 ${settled.length} 处`)
  }
  state.conflicts = state.conflicts.filter((c) => !rulings.some((r) => contested[Number(r.conflict)] === c))
}

// The answer: written from the board only, checked by the program, then by a
// verifier that did not write it. A plan cannot skip this step or replace it.
const FINAL = 'answer'
const writer = known.roles.includes(made.writer) && made.writer !== 'verifier' ? made.writer : known.roles.includes('equity-analyst') ? 'equity-analyst' : 'general-purpose'
const usable = steps.filter((s) => ['done', 'partial'].includes(results[s.id].status))
if (!usable.length) return { status: 'blocked', summary: '所有步骤都没有得到结果', gaps: state.gaps, needs: state.needs, plan: { steps } }
const left = [...state.needs, ...state.conflicts.map((c) => `来源不一致：${c}`)].slice(0, MAX_LEFT)
const final = {
  id: FINAL, by: writer, title: '撰写与核对', deliverable: 'claims', gate: 'verified', max: budget.steps > 3 ? 60 : 30,
  needs: steps.map((s) => s.id),
  goal: `${request()}\n\n根据上面协作板的内容写出最终答案。先直接回答问题，再给依据；需要对比时按同一口径做成表格，正文只写结论和原因。${left.length ? `\n没有解决的问题要如实说明，不要掩盖：\n${left.map((x) => `- ${x}`).join('\n')}` : ''}`,
  acceptance: ['每个数字和判断都引用协作板编号', '有争议的数字并列说明各自来源', '没有材料支持的部分写进 open_questions', ...(made.acceptance || [])],
}
const file = { id: 'file', by: 'action:render_claims', needs: [FINAL], goal: made.title || args.goal.slice(0, 30) }
const whole = { steps: [...steps, final, file], output: 'file' }
const end = await plan.run(whole, args, { results, topic, keep: true })
const answer = results[FINAL]
return {
  ...(end.how_to_report ? { how_to_report: end.how_to_report } : {}),
  status: end.status,
  answer: end.summary || null,
  ...(answer.status === 'failed' ? { summary: `撰写没有完成（${answer.reason}），各步骤的结果在协作板上` } : {}),
  file: (results.file.files || [{}])[0].path || null,
  files: end.files.filter((f) => !results.file.files || f.path !== results.file.files[0].path),
  checked: Boolean(answer.checked),
  gaps: end.gaps,
  needs: state.needs,
  conflicts: state.conflicts,
  removed: end.removed,
  replans,
  ...(state.filled ? { filled: state.filled } : {}),
  steps: end.steps,
  // As a declared workflow holds them: replace what was specific to this
  // request with {params.<name>} and pass it to SaveWorkflow.
  plan: whole,
}
