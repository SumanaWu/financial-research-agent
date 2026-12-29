// Steps as data, run in dependency order: the frozen global `plan`. A workflow
// declared in JSON, and the steps the `team` workflow has a model write, both
// run through `plan.run`, on the same engine, board and quality gate as a
// script. The fields of a step are documented in docs/WORKFLOWS.md.
(function () {
  const DONE = new Set(['done', 'partial'])
  const text = (v) => typeof v === 'string' ? v : JSON.stringify(v)
  const clip = (s, n) => s.length > n ? `${s.slice(0, n)}…（已截断，共 ${s.length} 字）` : s

  // What a step with tools hands back: findings that go on the board, the
  // files it wrote, what it still lacks and which sources disagree.
  // The fields of a finding are told in FINDINGS_NOTE: a schema that spelled
  // them out would pass the depth a dispatch may have.
  const FINDINGS = {
    type: 'object',
    properties: {
      status: gate.STATUS, summary: { type: 'string' }, findings: gate.list(40, ['text', 'sources']), files: gate.list(20, ['path']),
      needs: { type: 'array', maxItems: 8, items: {} }, conflicts: gate.strings(8),
    },
    required: ['status', 'summary', 'findings'],
  }
  const FINDINGS_NOTE = `findings 的每一条是 {"text", "sources", "topic", "as_of", "entity", "metric", "period", "value", "unit", "scope", "calc", "rejects"}，前两项必填；files 的每一条是 {"path", "what"}。text 是一句可以单独核对的事实或结论，数字写全单位和期间；sources 写真实来源：你写出的数据文件路径、网页完整网址、或协作板编号（如 b12）。同一个指标请同时填 entity、metric、period、value、unit，便于程序发现来源之间的冲突；数字只属于公司的一部分（某个分部、地区或产品）时，在 scope 写明是哪一部分，text 里也写。取到的数据先存成文件再引用。文件里没有、由你算出来的数，在 calc 里写出算式，用文件里的原数，如 ["(9804 - 7210) / 7210 = 36.0%"]：程序会重算，没有算式的会标成“没在文件里找到”。缺少的东西写进 needs，每一条是 {"what": "缺什么，写全对象、期间和口径", "by": "谁更可能拿到，如 data-prep 或 research", "blocks": true 或 false}：没有它这一步的目标就达不到，而且应当查得到，才写 true，程序会马上派人去补；你换个办法自己就能拿到的先自己拿。查过原始来源、对方没有披露的，写成一条 finding（写明查过哪里），不要写进 needs。来源互相矛盾、你又判断不了用哪个的，写进 conflicts；只是口径或重述不同、你已经说明白的，不算矛盾。查清了协作板上哪一条是错的，就在给出正确数字的那条 finding 里写 "rejects": ["b63"]，被否定的条目不能再被引用。`

  // A table is written cell by cell, each a claim of its own: one wrong figure
  // then costs one cell and not the row, and every cell keeps its sources.
  const CELLS = ` Only IDs like b12 can be cited, and never one marked 已否定; for one marked 有争议 use the version with the better source (a filing over a data vendor), the program prints the other version below the answer; the 步骤 summaries tell you what was done and are not a source. One claim, one thing: at most three figures in a sentence. Every figure you calculate comes with its calculation in "calc", made of figures from the cited entries: {"text": "…研发费用增长 36.0%", "sources": ["b3", "b7"], "calc": ["(9804 - 7210) / 7210 = 36.0%"]}; the program does the sum again. For a comparison across companies or periods, or whenever a table is asked for, give each table cell as its own claim: {"text": "微软 FY2025 资本开支为 645.51 亿美元", "sources": ["b3"], "cell": {"table": "资本开支对比", "row": "资本开支", "col": "微软 FY2025", "value": "645.51 亿美元"}}. "value" is copied from the text; row and column names are spelled the same in every cell. Do not repeat a table's figures as prose, and do not write a claim that only lists sources, missing data or what the program does: sources are numbered by the program, and gaps go in open_questions.`

  // {params.x}, {steps.id} and {steps.id.field} in a goal, an input or a
  // step's `with`. A string that is one placeholder keeps the value's type.
  const fill = (value, scope) => {
    if (Array.isArray(value)) return value.map((v) => fill(v, scope))
    if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, fill(v, scope)]))
    if (typeof value !== 'string') return value
    const read = (path) => path.split('.').reduce((at, key) => (at === null || at === undefined ? undefined : at[key]), scope)
    const only = value.match(/^\{((?:params|steps)[\w.-]*)\}$/)
    if (only) return read(only[1]) ?? null
    return value.replace(/\{((?:params|steps)[\w.-]*)\}/g, (all, path) => {
      const found = read(path)
      return found === undefined || found === null ? '（未提供）' : text(found)
    })
  }

  // A gap is filled when it shows, by a step the program adds before anything
  // that waits for the one that reported it. Only what the step says its goal
  // cannot do without, in a small task, and once: what a second role cannot
  // find either is a gap to report.
  const FILLS_PER_STEP = 2
  const FILLS_PER_RUN = 6
  const FILLERS = ['data-prep', 'research']
  const needText = (n) => typeof n === 'string' ? n : n && typeof n.what === 'string' ? n.what : ''
  const fillsFor = (step, r) => {
    const groups = {}
    const other = step.by === 'data-prep' ? 'research' : 'data-prep'
    const add = (role, key, line) => { (groups[role] = groups[role] || { needs: [], conflicts: [] })[key].push(line) }
    // Whoever reported a gap has already looked, so its own role is no filler.
    for (const n of (r.needs_by || []).filter((x) => x.blocks)) add(FILLERS.includes(n.by) && n.by !== step.by ? n.by : other, 'needs', n.what)
    // Sources that disagree are settled at the original, when one side has not
    // been there yet.
    for (const c of (r.conflicts || []).filter((x) => !(r.tried || []).includes(x))) add('data-prep', 'conflicts', c)
    return Object.entries(groups).slice(0, FILLS_PER_STEP).map(([role, g], i) => ({
      id: `${step.id}-fill${i + 1}`, by: role, needs: [step.id], optional: true, fills: step.id, took: g, size: 'small',
      title: `补：${step.title || step.id}`.slice(0, 40), deliverable: 'findings',
      goal: [
        `步骤“${step.title || step.id}”已经完成，但还有下面的问题。只补这些，不重做那一步。那一步的目标是：${clip(text(step.goal || ''), 600)}`,
        g.needs.length ? `缺少：\n${g.needs.map((n) => `- ${n}`).join('\n')}` : '',
        g.conflicts.length ? `来源不一致，去查原始来源（公司申报优先于数据商），用正确的一条否定错误的一条：\n${g.conflicts.map((c) => `- ${c}`).join('\n')}` : '',
        '前一位已经找过。去本该写明它的来源看一次：写了就取来，没写就记“未披露”，这就是结果，不要用更早的年份或别的网站去推断。',
      ].filter(Boolean).join('\n\n'),
    }))
  }

  // What one finished step passes to those that need it.
  const handOver = (step, r) => {
    const head = `### 步骤 ${step.id}（${step.title || step.by}）：${r.status}${r.reason ? `，${r.reason}` : ''}`
    if (!DONE.has(r.status)) return `${head}\n没有结果，按缺口处理，不要猜。`
    const lines = [head]
    if (r.summary) lines.push(r.summary)
    if (r.claims && r.claims.length) lines.push(r.claims.map((c) => `- ${JSON.stringify(c)}`).join('\n'))
    if (r.files && r.files.length) lines.push(`文件：\n${r.files.map((f) => `- ${f.path}${f.what ? `（${f.what}）` : ''}`).join('\n')}`)
    if (r.value !== undefined && !r.claims && !r.summary) lines.push(clip(text(r.value), 12000))
    return lines.join('\n')
  }

  const run = async (spec, given, options = {}) => {
    const params = given && typeof given === 'object' ? given : {}
    const steps = [...spec.steps]
    const results = options.results || {}
    // Steps an earlier round added to fill gaps come back beside what they filled.
    for (const [id, r] of Object.entries(results)) {
      const at = r.fills && !steps.some((s) => s.id === id) ? steps.findIndex((s) => s.id === r.fills) : -1
      if (at >= 0) steps.splice(at + 1, 0, r.step)
    }
    const byId = Object.fromEntries(steps.map((s) => [s.id, s]))
    const scope = { params, steps: {} }
    const mode = spec.evidence || (params.research ? 'research' : 'board')
    const target = params.research ? { research: params.research } : {}
    let common = null
    const extra = {} // step id -> the steps added to fill its gaps
    let filled = Object.values(results).filter((r) => r.fills).length

    // The evidence every closed or gated step shares, read once: it opens
    // each of their prompts, so they share one cached prefix.
    const evidenceOf = (topic) => {
      if (mode === 'research') {
        if (!common) common = act('evidence', { topic: clip(options.topic || topic, 480), ...target })
        return common
      }
      return null
    }
    // What the needed steps put on the board, and nothing else: no broadcast.
    // One without tools gets all of it: what is left out it cannot look up.
    const boardOf = async (step, limit) => {
      const from = [...upstream(step)]
      return from.length ? await act('board_read', { steps: from, limit }) : { text: '', ids: [] }
    }
    const upstream = (step, seen = new Set()) => {
      for (const id of (step.needs || []).flatMap((n) => [n, ...(extra[n] || [])])) if (!seen.has(id) && id !== step.id) { seen.add(id); if (byId[id]) upstream(byId[id], seen) }
      return seen
    }

    const settle = async (step, r) => {
      const out = { id: step.id, by: step.by, status: r.status, ...r }
      results[step.id] = out
      scope.steps[step.id] = out.claims ? { ...out, text: out.claims.map((c) => c.text).join('\n') } : { ...out, text: out.summary || text(out.value ?? '') }
      return out
    }

    const execute = async (step) => {
      const [kind, name] = step.by.includes(':') ? step.by.split(/:(.*)/s) : ['role', step.by]
      const filled = { ...step, goal: fill(step.goal || '', scope), inputs: fill(step.inputs || [], scope), with: fill(step.with || {}, scope) }
      if (kind === 'action') {
        const opts = { ...target, ...filled.with }
        if ((name === 'render_claims' || name === 'check_claims') && !opts.claims) {
          opts.claims = (step.needs || []).flatMap((id) => (results[id] && results[id].claims) || [])
        }
        if (name === 'render_claims') {
          if (mode === 'research' && !opts.id) opts.id = (await evidenceOf(options.topic || filled.goal || step.id)).id
          opts.notes = { removed: Object.values(results).flatMap((r) => r.removed || []), gaps: gaps(), ...(opts.notes || {}) }
          opts.title = opts.title || filled.goal || step.title || ''
        }
        const value = await act(name, opts)
        if (name === 'data') {
          if (value.error) return { status: 'failed', reason: value.error, detail: value.detail }
          // Rows that are facts already go on the board, where they can be cited.
          const facts = value.data.filter((r) => r && r.text && Array.isArray(r.sources) && r.sources.length)
          if (!facts.length) return { status: value.count ? 'done' : 'blocked', value }
          const posted = await act('board_post', { step: step.id, author: '程序', findings: facts })
          return { status: 'done', value, summary: `程序取到 ${facts.length} 条事实`, entries: posted.ids }
        }
        return { status: 'done', value, ...(value && value.file ? { files: [{ path: value.file }] } : {}), ...(value && value.markdown ? { summary: value.markdown } : {}) }
      }
      if (kind === 'workflow') {
        const value = await workflow(name, filled.with)
        return { status: value && value.status === 'blocked' ? 'blocked' : 'done', value, summary: value && (value.answer || value.summary || value.markdown) }
      }
      return await dispatch(filled, name)
    }

    const dispatch = async (step, role) => {
      const wants = step.deliverable || (step.gate === 'verified' ? 'claims' : 'findings')
      const gated = step.gate === 'verified'
      const closed = step.closed ?? (gated || wants === 'claims')
      const board = await boardOf(step, closed ? 100000 : 24000)
      const shared = closed || gated ? await evidenceOf(step.goal) : null
      const material = [
        shared ? shared.text : '',
        board.text,
        (step.needs || []).flatMap((id) => [id, ...(extra[id] || [])]).filter((id) => id !== step.id).map((id) => handOver(byId[id], results[id])).join('\n\n'),
        step.inputs.length ? `## 其他输入\n${step.inputs.map((x) => `- ${x}`).join('\n')}` : '',
      ].filter(Boolean).join('\n\n')
      const note = gate.taskNote({
        goal: step.goal,
        inputs: material ? '上面的材料' : '没有前置材料',
        scope: closed ? '只用本消息里的材料（没有工具，不能打开文件），不联网' : '可以使用你自己的工具；只做这一步，不要重做前面步骤已经完成的工作',
        deliverable: wants === 'claims' ? '{"status", "claims": [{"text", "sources", "view"?, "calc"?}], "open_questions", "needs"}'
          : wants === 'findings' ? '{"status", "summary", "findings", "files", "needs", "conflicts"}'
            : wants === 'text' ? '正文文字' : '符合下面 JSON Schema 的结果',
        acceptance: (step.acceptance || []).join('；') || (wants === 'claims' ? '每个数字和判断都引用上面材料里的编号；证据不够就写进 needs' : '每条事实都有真实来源；数字带单位、期间和数据时点'),
      })
      const rules = wants === 'claims'
        ? 'Write in the language of the goal (Simplified Chinese when it is Chinese). Each claim is one or two plain sentences; put the IDs of the material that supports it in "sources", never inside the text. Every number must come from a cited ID. ' + gate.VIEW + ' ' + gate.CALC + (mode === 'board' ? CELLS : '')
        : wants === 'findings' ? FINDINGS_NOTE : ''
      const prompt = [material, note, rules].filter(Boolean).join('\n')
      const label = step.title || step.id
      const base = { label, phase: options.phase || label, ...(step.timeout ? { timeout: step.timeout } : {}), ...(step.size ? { size: step.size } : {}) }
      const opts = closed ? gate.roleOf(role, base) : { agentType: role, fallback: gate.roles[role] || [], ...base }

      if (wants === 'claims') {
        const schema = gate.claimsSchema(step.max || 14)
        const draft = await gate.attempt(prompt, { ...opts, schema })
        if (!draft.ok) return { status: 'failed', reason: draft.reason, detail: draft.detail }
        const claims = (draft.value.claims || []).filter(gate.validCitations)
        const needs = draft.value.needs || []
        if (!gated || !claims.length) return { status: claims.length ? 'done' : 'blocked', claims, needs, open: draft.value.open_questions || [] }
        const id = shared ? shared.id : null
        const unit = {
          key: step.id, label, items: claims, needs, max: step.max || 14, evidence: material, write: () => prompt,
          writer: { agentType: role, phase: base.phase, ...(step.timeout ? { timeout: step.timeout } : {}) },
          verifier: { essential: true, phase: base.phase },
          fields: mode === 'board' ? '"text", "sources", "view"?, "calc" and "cell" (when it needs them)' : undefined,
          verifyContext: claims.some((c) => c.cell) ? 'A claim with "cell" is shown in a table at that row and column: it is also wrong when the row or column does not say what the sentence says.' : '',
          check: (items) => act('check_claims', { ...target, ...(id ? { id } : {}), claims: items }),
          lookup: async (u) => {
            if (!u.needs.length) return null
            const extra = await act('lookup', { ...target, ...(id ? { id } : {}), needs: u.needs.slice(0, 6) }).catch(() => null)
            return extra && extra.text ? extra : null
          },
        }
        await gate.verified(unit)
        const unchecked = unit.q.rounds[0].verifier === null
        return {
          status: unchecked ? 'failed' : unit.items.length ? (unit.q.removed.length ? 'partial' : 'done') : 'blocked',
          ...(unchecked ? { reason: 'no_receipt' } : {}),
          claims: unit.items, needs, open: draft.value.open_questions || [],
          removed: unit.q.removed.map((r) => r.text), checked: !unchecked, quality: unit.q,
        }
      }
      if (wants === 'findings') {
        const reply = await gate.attempt(prompt, { ...opts, schema: FINDINGS })
        if (!reply.ok) return { status: 'failed', reason: reply.reason, detail: reply.detail }
        const v = reply.value
        const lacks = (v.needs || []).map((n) => ({ what: needText(n), by: n && n.by, blocks: Boolean(n) && n.blocks === true })).filter((n) => n.what)
        const needs = lacks.map((n) => n.what)
        const posted = await act('board_post', { step: step.id, author: role, findings: v.findings || [], files: v.files || [], needs, conflicts: v.conflicts || [] })
        return { status: v.status || 'done', summary: v.summary, files: v.files || [], needs, needs_by: lacks, conflicts: [...(v.conflicts || []), ...(posted.conflicts || [])], tried: posted.at_original || [], entries: posted.ids }
      }
      const schema = typeof wants === 'object' ? { schema: wants } : {}
      const reply = await gate.attempt(prompt, { ...opts, ...schema })
      return reply.ok ? { status: 'done', value: reply.value, ...(typeof reply.value === 'string' ? { summary: reply.value } : {}) } : { status: 'failed', reason: reply.reason, detail: reply.detail }
    }

    const gaps = () => steps.flatMap((s) => {
      const r = results[s.id]
      if (!r) return []
      const title = s.title || s.id
      const out = []
      if (r.status === 'failed') out.push(`${title}：没有完成（${r.reason || '未说明原因'}）`)
      if (r.status === 'blocked') out.push(`${title}：材料不足，没有结果`)
      if (r.status === 'skipped' && r.reason) out.push(`${title}：未执行（${r.reason}）`)
      return out.concat((r.open || []).map((x) => `${title}：${x}`))
    })

    const showPlan = () => act('show_plan', { steps: steps.map((s) => ({ id: s.id, title: s.title || s.id, by: s.by, needs: s.needs || [] })) })
    const fillGaps = async (step, r) => {
      if (mode !== 'board' || spec.fill === false || options.fill === false || !r.entries || step.fills || !DONE.has(r.status)) return
      const added = fillsFor(step, r).slice(0, Math.max(0, FILLS_PER_RUN - filled))
      if (!added.length) return
      filled += added.length
      for (const s of added) { steps.splice(steps.indexOf(byId[step.id]) + 1, 0, s); byId[s.id] = s }
      await showPlan()
      log(`${step.title || step.id}：补 ${added.map((s) => `${s.took.needs.length + s.took.conflicts.length} 项（${s.by}）`).join('、')}`)
      const done = await Promise.all(added.map(start))
      extra[step.id] = added.map((s) => s.id)
      added.forEach((s, i) => {
        Object.assign(done[i], { fills: step.id, step: s })
        // Tried either way, so no new plan is asked for the same thing; what
        // the filler did not find it reports as its own need.
        r.tried = [...(r.tried || []), ...s.took.needs, ...s.took.conflicts]
        if (!DONE.has(done[i].status)) return
        r.needs = r.needs.filter((n) => !s.took.needs.includes(n))
        r.conflicts = r.conflicts.filter((c) => !s.took.conflicts.includes(c))
        done[i].tried = [...(done[i].needs || []), ...(done[i].conflicts || [])]
      })
    }

    // Each step starts once everything it needs has settled. A failed step is
    // a gap for those after it; a step all of whose inputs failed is skipped.
    await showPlan()
    const started = {}
    const start = (step) => started[step.id] || (started[step.id] = (async () => {
      // Settled in an earlier round, a failure too: a new plan adds steps of its
      // own rather than paying for the same failure again.
      if (results[step.id]) {
        const known = Object.keys(results).filter((id) => results[id].fills === step.id && byId[id])
        if (known.length) extra[step.id] = known
        return settle(step, results[step.id])
      }
      const before = await Promise.all((step.needs || []).filter((id) => id !== step.fills).map((id) => start(byId[id])))
      if (step.when && !fill(`{${step.when}}`, scope)) return settle(step, { status: 'skipped' })
      if (before.length && before.every((r) => !DONE.has(r.status))) return settle(step, { status: 'skipped', reason: '前置步骤都没有结果' })
      phase(step.title || step.id)
      try {
        const out = await settle(step, await execute(step))
        await fillGaps(step, out)
        return out
      } catch (e) {
        if (e instanceof TypeError || (e && e.name === 'NeedsInput')) throw e
        return settle(step, { status: 'failed', reason: 'error', detail: String((e && e.message) || e) })
      }
    })())
    await Promise.all([...steps].map(start))

    const last = spec.output || spec.steps[spec.steps.length - 1].id
    const out = results[last]
    const failed = steps.filter((s) => !DONE.has(results[s.id].status) && !(results[s.id].status === 'skipped' && !results[s.id].reason))
    const hard = failed.filter((s) => !s.optional)
    // A rendered file is as checked as the sentences it was made from.
    const checked = (id) => Boolean(results[id].checked) || (/^action:render_claims$/.test(byId[id].by) && (byId[id].needs || []).some(checked))
    return {
      ...(checked(last) ? { how_to_report: gate.HOW_TO_REPORT } : {}),
      status: !DONE.has(out.status) ? 'blocked' : hard.length || out.status === 'partial' ? 'partial' : 'done',
      output: last,
      ...(out.claims ? { claims: out.claims } : {}),
      ...(out.summary ? { summary: out.summary } : {}),
      ...(out.value !== undefined && !out.claims && !out.summary ? { value: out.value } : {}),
      files: steps.flatMap((s) => results[s.id].files || []),
      steps: steps.map((s) => ({ id: s.id, by: s.by, status: results[s.id].status, ...(results[s.id].reason ? { reason: results[s.id].reason } : {}) })),
      gaps: gaps(),
      needs: [...new Set(steps.flatMap((s) => results[s.id].needs || []))],
      conflicts: [...new Set(steps.flatMap((s) => results[s.id].conflicts || []))],
      tried: [...new Set(steps.flatMap((s) => results[s.id].tried || []))],
      removed: steps.flatMap((s) => results[s.id].removed || []),
      ...(filled ? { filled: steps.filter((s) => results[s.id].fills).map((s) => ({ id: s.id, for: results[s.id].fills, by: s.by, status: results[s.id].status })) } : {}),
      ...(options.keep ? { results } : {}),
    }
  }

  Object.defineProperty(globalThis, 'plan', {
    value: Object.freeze({ run, fill, FINDINGS, FINDINGS_NOTE }), writable: false, configurable: false,
  })
})()
