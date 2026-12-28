// A bounded debate, as the frozen global `discuss`: two sides argue a question
// from the same closed evidence, answer each other once, and a third who
// argued neither side rules. Nobody votes: copies of one model agree with each
// other far more often than they are right, so what counts is which evidence a
// point rests on and whether the other side could answer it.
//
// Five dispatches at most, each closed-book: two openings and two replies in
// parallel, then the ruling. The program keeps the points, not a model.
(function () {
  // Read when used: this file loads before gate.js.
  const shapes = () => {
    const OPENING = {
      type: 'object',
      properties: { points: gate.list(5, ['text', 'sources']), wrong_if: gate.strings(3), needs: gate.strings(4) },
      required: ['points'],
    }
    const REPLY = {
      type: 'object',
      properties: { answers: gate.list(5, ['point', 'stance', 'text']), needs: gate.strings(4) },
      required: ['answers'],
    }
    const RULING = {
      type: 'object',
      properties: {
        decision: { type: 'string' }, reason: { type: 'string' }, sources: gate.strings(12),
        strongest_objection: { type: 'string' }, wrong_if: gate.strings(4), missing: gate.strings(6),
        rulings: gate.list(10, ['point', 'holds']),
      },
      required: ['decision', 'reason', 'sources', 'strongest_objection'],
    }
    return { OPENING, REPLY, RULING }
  }

  const cited = (item, ids) => Array.isArray(item.sources) && item.sources.length && (!ids || item.sources.every((s) => ids.has(s)))
  const show = (points) => points.map((p) => `- [${p.id}] ${p.text}（依据：${p.sources.join('、')}）${p.answer ? `\n  对方${STANCE[p.answer.stance] || '回应'}：${p.answer.text}` : '\n  对方没有回应'}`).join('\n') || '（没有站得住的论点）'
  const STANCE = { concede: '承认', rebut: '反驳', qualify: '部分承认' }

  const COMMON = 'Write in the language of the question. Use only the material above; put the IDs that support a point in "sources", never in the text. A point without a source does not count. Return JSON only.'
  const ask = (evidence, question, rules) => `${evidence}\n\n## 要讨论的问题\n${question}\n${rules ? `\n${rules}\n` : ''}`

  // One closed ruling on the evidence, with the arguments heard when there were any.
  const rule = (base, { goal, acceptance, by, label, at, timeout, choices, allowed, heard = '' }) => gate.attempt(
    `${base}\n${gate.taskNote({
      goal,
      deliverable: `{"decision", "reason", "sources", "strongest_objection", "wrong_if", "missing"${heard ? ', "rulings": [{"point", "holds", "why"}]' : ''}}`,
      acceptance: `${choices.length ? `decision 只能是：${choices.join('、')}；` : ''}${acceptance}；理由和最强反对意见都要有依据；证据不足就选最稳妥的一项并在 missing 写明缺什么`,
    })}\n${heard}${COMMON}`,
    gate.roleOf(by, { label, phase: at, schema: shapes().RULING, timeout }),
    (v) => (choices.length && !choices.includes(v.decision)) || !cited(v, allowed) ? null : v,
  )

  // The same question to one judge who hears no arguments.
  const decide = async ({ question, evidence, ids = null, by = 'research-editor', label = '独立判断', choices = [], phase: at = 'Discuss', timeout = 180, rules = '' }) => {
    const reply = await rule(ask(evidence, question, rules), {
      goal: `独自根据证据作出判断：${question}`, acceptance: '先想清楚正反两面，再下结论', by, label, at, timeout, choices, allowed: ids ? new Set(ids) : null,
    })
    return reply.ok ? { status: 'done', ruling: reply.value } : { status: 'partial', ruling: null, reason: reply.reason }
  }

  // question: what is to be decided. sides: two of {key, stance, by}. evidence:
  // the shared text; ids: the citations it allows. judge: who rules. choices:
  // the decisions open to the judge, "do nothing" among them where that exists.
  const run = async ({ question, evidence, ids = null, sides, judge = 'research-editor', choices = [], phase: at = 'Discuss', timeout = 180, rules = '' }) => {
    if (!Array.isArray(sides) || sides.length !== 2) throw new TypeError('discuss takes two sides')
    const { OPENING, REPLY } = shapes()
    const allowed = ids ? new Set(ids) : null
    const base = ask(evidence, question, rules)

    const openings = await parallel(sides.map((side) => () => gate.attempt(
      `${base}\n${gate.taskNote({
        goal: `你只负责论证这一方：${side.stance}。写出最强的理由，按说服力排序`,
        deliverable: '{"points": [{"text", "sources"}], "wrong_if": ["出现什么情况说明这一方错了"], "needs"}',
        acceptance: '最多 5 点，每点一两句，各有依据；只写真正支持这一方的，不凑数；不替对方说话',
      })}\n${COMMON}`,
      gate.roleOf(side.by, { label: side.label || side.key, phase: at, schema: OPENING, timeout }),
    )))
    const kept = sides.map((side, i) => {
      const points = openings[i] && openings[i].ok ? openings[i].value.points || [] : []
      return points.filter((p) => cited(p, allowed)).map((p, k) => ({ id: `${side.key}${k + 1}`, text: p.text, sources: p.sources, answer: null }))
    })
    const dropped = sides.reduce((n, side, i) => n + (openings[i] && openings[i].ok ? (openings[i].value.points || []).length - kept[i].length : 0), 0)

    // Each side answers the other's points: concede, or rebut with evidence.
    const replies = await parallel(sides.map((side, i) => async () => {
      const against = kept[1 - i]
      if (!against.length) return null
      return await gate.attempt(
        `${base}\n${gate.taskNote({
          goal: `你代表这一方：${side.stance}。逐条回应对方的论点`,
          deliverable: '{"answers": [{"point": "论点编号", "stance": "concede|rebut|qualify", "text", "sources"}], "needs"}',
          acceptance: '每条都要回应；对方有理就承认，不为赢而反驳；反驳必须给出依据，没有依据就是承认',
        })}\n## 对方的论点\n${show(against)}\n${COMMON}`,
        gate.roleOf(side.by, { label: `${side.label || side.key} 回应`, phase: at, schema: REPLY, timeout }),
      )
    }))
    replies.forEach((reply, i) => {
      if (!reply || !reply.ok) return
      for (const a of reply.value.answers || []) {
        const point = kept[1 - i].find((p) => p.id === String(a.point || '').replace(/[[\]]/g, ''))
        if (!point || !STANCE[a.stance]) continue
        // A rebuttal with nothing under it is an objection, not an answer.
        point.answer = a.stance === 'rebut' && !cited(a, allowed) ? null : { stance: a.stance, text: a.text, sources: a.sources || [] }
      }
    })

    const points = kept.flat()
    const agreed = points.filter((p) => p.answer && p.answer.stance === 'concede')
    const open = points.filter((p) => !agreed.includes(p))
    const needs = [...new Set([...openings, ...replies].flatMap((r) => (r && r.ok && r.value.needs) || []))].slice(0, 8)
    if (!points.length) return { status: 'blocked', points, agreed, open, needs, dropped, ruling: null }

    const ruling = await rule(base, {
      goal: `你没有参与讨论。根据证据裁定：${question}`, acceptance: '看证据，不看哪边论点多', by: judge, label: '裁定', at, timeout, choices, allowed,
      heard: `## ${sides[0].stance}\n${show(kept[0])}\n\n## ${sides[1].stance}\n${show(kept[1])}\n${needs.length ? `\n## 双方都说缺少\n${needs.map((n) => `- ${n}`).join('\n')}\n` : ''}`,
    })
    return { status: ruling.ok ? 'done' : 'partial', points, agreed, open, needs, dropped, ruling: ruling.ok ? ruling.value : null, ...(ruling.ok ? {} : { reason: ruling.reason }) }
  }

  Object.defineProperty(globalThis, 'discuss', { value: Object.freeze({ run, decide }), writable: false, configurable: false })
})()
