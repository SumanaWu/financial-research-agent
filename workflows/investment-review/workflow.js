export const meta = {
  name: 'investment-review',
  description: 'Decide on one stock: program data, two analysts, one round of argument, a ruling by neither side, a checked conclusion',
}

const symbol = String(args.symbol || '').trim().toUpperCase()
const horizon = args.horizon || '6 到 12 个月'

// The figures are the program's: one call, no model. Two analysts then look
// side by side at what the figures do not say about the business and its
// price, and at what is known about what comes next.
const results = {}
const data = { id: 'data', by: 'action:data', title: '程序取数', with: { call: 'decision_brief', args: { symbol } } }
await plan.run({ steps: [data] }, args, { results })
if (results.data.status !== 'done') return { status: 'blocked', summary: `没能取到 ${symbol} 的数据：${results.data.detail || results.data.reason}`, gaps: [results.data.detail || results.data.reason] }
const brief = results.data.value
const held = typeof args.holds === 'boolean' ? args.holds : Boolean(brief.held)
const choices = held ? ['加仓', '不动', '减仓', '卖出'] : ['买入', '不买']
const said = (await inbox()).map((m) => m.text)
const context = [
  `标的：${symbol}。${held ? '已经持有。' : '目前没有持有。'}持有期限：${horizon}。`,
  args.question ? `起因：${args.question}` : '',
  said.length ? `用户补充：${said.join('；')}` : '',
].filter(Boolean).join('\n')
const analysts = [
  {
    id: 'business', by: 'equity-analyst', title: '业务与估值', deliverable: 'findings', optional: true, needs: ['data'],
    goal: `${context}\n\n上面的数字是程序取的，直接引用编号，不用再查。查清两件事：一、增长和利润率靠什么、能不能持续（分部、价格、销量、一次性项目）；二、现在的价格贵不贵：按摊薄股数算出市盈率和自由现金流收益率，和它自己过去几年或两三家同类公司比较，并写出算式。最多 10 条发现，只写影响买卖判断的。`,
  },
  {
    id: 'news', by: 'research', title: '消息与催化', deliverable: 'findings', optional: true, needs: ['data'],
    goal: `${context}\n\n上面的数字和申报是程序取的，直接引用编号，不用再查。查清：最近一个月影响它的主要消息（先用 tools.market_checks.verify_news 核实，注明是官方、多家还是单一来源），未来半年有日期的事件（财报、监管、产品、宏观发布），以及市场主要在担心什么。最多 8 条发现，正反都要有，没有查到就直说。`,
  },
]
const steps = [data, ...analysts]
// What an analyst could not find is named in the ruling; nobody is sent again.
const team = await plan.run({ steps, fill: false }, args, { results, keep: true })

phase('Discuss')
const board = await act('board_read', { steps: steps.map((s) => s.id), limit: 40000 })
const debate = await discuss.run({
  question: `${context}\n现在应当怎么做？和把这笔钱放在 SPY 里相比，值不值得？`,
  evidence: board.text, ids: board.ids,
  sides: held
    ? [{ key: 'more', stance: '应当继续持有或加仓', by: 'equity-analyst' }, { key: 'less', stance: '应当减仓或卖出，换成 SPY 更好', by: 'research-editor' }]
    : [{ key: 'buy', stance: '现在应当买入', by: 'equity-analyst' }, { key: 'pass', stance: '现在不应当买，持有 SPY 更好', by: 'research-editor' }],
  judge: 'research-editor', choices,
  rules: `“${held ? '不动' : '不买'}”是正常的结论：证据没有明显偏向一方，或关键事实只有单一来源时，就选它。`,
})
if (!debate.ruling) {
  return { status: 'partial', summary: `${symbol}：没有得到裁定（${debate.reason || '双方没有站得住的论点'}）`, points: debate.points, gaps: [...brief.gaps, ...team.gaps], needs: debate.needs }
}
const ruling = debate.ruling

// The conclusion a reader acts on is written from the ruling and checked like
// any answer: the program on its figures, a verifier on its sentences.
phase('Conclude')
const FINAL = 'conclusion'
const points = debate.points.map((p) => `- ${p.text}（依据 ${p.sources.join('、')}）${p.answer ? `；对方${{ concede: '承认', rebut: '反驳', qualify: '部分承认' }[p.answer.stance]}：${p.answer.text}` : ''}`).join('\n')
const end = await plan.run({
  fill: false,
  steps: [
    ...steps,
    {
      id: FINAL, by: 'equity-analyst', title: '结论', deliverable: 'claims', gate: 'verified', max: 12, needs: steps.map((s) => s.id),
      inputs: [`裁定：${JSON.stringify(ruling)}`, `双方论点：\n${points}`],
      goal: `${context}\n\n把下面已经作出的裁定写成给投资者看的结论，不改变裁定：先用一句话说做什么（${ruling.decision}），再写两到四条最重要的依据，然后是最强的反对意见、什么情况说明判断错了、以及和持有 SPY 相比的看法。每句都要引用协作板编号，观点写明是判断。`,
      acceptance: ['第一句就是结论', '最强的反对意见单独成句，不弱化', '没有依据的推测不写'],
    },
    { id: 'file', by: 'action:render_claims', needs: [FINAL], goal: `${symbol} 投资讨论：${ruling.decision}` },
  ],
  output: 'file',
}, args, { results })

// What the simulated account could still put into it, by its limits. The
// order itself is checked again, against every limit, when it is placed.
const account = brief.account
const room = account ? Math.max(0, Math.floor(Math.min(
  account.equity * account.limits.max_position - (brief.held ? brief.held.value : 0), account.cash - account.equity * account.limits.min_cash))) : null
return {
  ...(end.how_to_report ? { how_to_report: end.how_to_report } : {}),
  status: end.status,
  symbol, decision: ruling.decision, reason: ruling.reason, objection: ruling.strongest_objection, wrong_if: ruling.wrong_if || [], review_on: brief.review_on,
  answer: end.summary || null,
  ...(room === null ? {} : { account_room_usd: room }),
  argued: debate.points.length, conceded: debate.agreed.length, missing: [...new Set([...(ruling.missing || []), ...debate.needs])].slice(0, 6),
  file: ((results.file && results.file.files) || [{}])[0].path || null,
  gaps: [...brief.gaps, ...team.gaps, ...end.gaps], removed: end.removed,
}
