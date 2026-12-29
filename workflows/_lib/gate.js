// The shared library every workflow script can use, as the frozen global
// `gate`: dispatch with a retry that fits the failure, the per-sentence
// receipt of a verifier, and `gate.verified(unit)`, the quality gate the
// company research, its follow-ups, memos and any other workflow deliver
// through: program check, verifier, one revision of what failed, second
// check, and out with what still fails.
//
// Evaluated once per run, after the prelude and before the script. What a
// unit is made of is documented in docs/WORKFLOWS.md.
(function () {
  const roles = {
    // Who stands in when an operator switched a role off (subagents.enabled).
    // A writer never stands in for the verifier: no one checks their own work.
    'sec-analyst': ['equity-analyst'],
    'equity-analyst': ['sec-analyst'],
    'valuation-analyst': ['sec-analyst'],
    verifier: ['research-editor'],
    'research-editor': ['verifier'],
  }

  // --- dispatches -------------------------------------------------------------

  // A closed-book dispatch: no tools, the evidence is in the prompt.
  const roleOf = (agentType, opts) => ({ agentType, fallback: roles[agentType] || [], closed: true, ...opts })

  // What a second try can cure. A cancelled child, a spent cap or a call the
  // run refused gives the same answer again.
  const RETRY = { timeout: 0, invalid_schema: 0, error: 0, rate_limited: 8, provider_error: 4 }

  // One dispatch, sent once more when the failure is one a retry can cure.
  // Never throws: {ok, value, reason, detail, tries}. `read` turns the reply
  // into what the caller wants; null means the reply is unusable.
  const attempt = async (prompt, opts = {}, read = (v) => v) => {
    let last = { ok: false, value: null, reason: 'error', detail: '' }
    for (let tries = 1; tries <= 2; tries++) {
      const wait = tries > 1 ? RETRY[last.reason] : 0
      const note = tries > 1 && last.reason === 'invalid_schema' && last.detail
        ? `\n\n你上一次的回复没有通过格式检查：${last.detail}\n请重新给出完整回复，只改格式问题。` : ''
      let reply
      try {
        reply = await agentResult(prompt + note, wait ? { ...opts, delay: wait * (0.5 + Math.random()) } : opts)
      } catch (e) {
        // Refused as invalid (an unknown role, a prompt over the cap).
        last = { ok: false, value: null, reason: 'refused', detail: String((e && e.message) || e), tries }
        break
      }
      if (reply.ok) {
        const value = await read(reply.value)
        if (value !== null && value !== undefined) return { ok: true, value, tries }
        reply = { ok: false, reason: 'invalid_schema', detail: '' }
      }
      last = { ok: false, value: null, reason: reply.reason || 'error', detail: reply.detail || '', tries }
      if (!(last.reason in RETRY)) break
    }
    log(`${opts.label || 'dispatch'}: no answer (${last.reason}${last.tries > 1 ? ', tried twice' : ''})`)
    return last
  }
  const ask = async (prompt, opts, read) => (await attempt(prompt, opts, read)).value

  // The task note every dispatch carries: goal, inputs, scope, deliverable, acceptance.
  const taskNote = ({ goal, inputs = '上面的材料', scope = '只用本消息里的材料（没有工具，不能打开文件），不联网', deliverable, acceptance }) =>
    `## 任务单\n- 目标：${goal}\n- 输入：${inputs}\n- 范围：${scope}\n- 交付：${deliverable}\n- 验收：${acceptance}\n`

  // --- shapes -----------------------------------------------------------------

  const list = (maxItems, required) => ({ type: 'array', maxItems, items: { type: 'object', ...(required ? { required } : {}) } })
  const strings = (maxItems) => ({ type: 'array', maxItems, items: { type: 'string' } })
  const STATUS = { type: 'string', enum: ['done', 'partial', 'blocked'] }
  // Cited sentences: {text, sources}, plus what the writer lacks.
  const claimsSchema = (maxItems = 14, required = ['text', 'sources'], more = {}) => ({
    type: 'object',
    properties: { status: STATUS, claims: list(maxItems, required), open_questions: strings(6), needs: strings(6), ...more },
    required: ['status', 'claims'],
  })
  // One verdict per claim sent: a claim the verifier leaves out is not passed.
  const VERDICT = {
    type: 'object',
    properties: { results: list(60, ['claim', 'ok']), issues: list(10, ['problem']) },
    required: ['results'],
  }
  // A revision returns only what it changes; claims it does not list stay as they were.
  const FIXES = { type: 'object', properties: { fixes: list(40), title: { type: 'string' } }, required: ['fixes'] }

  const TEXT_FIELDS = ['text', 'statement', 'reason', 'proposed_statement']
  const textOf = (item) => String((item && (item.text || item.statement || item.reason)) || '')
  // A malformed citation group must be rewritten, never truncated or sent to
  // the host where it would abort the entire run.
  const validCitations = (item) => Boolean(item) && typeof (item.text || item.reason || item.statement) === 'string' &&
    textOf(item).length <= 2000 && (item.proposed_statement || '').length <= 2000 &&
    Array.isArray(item.sources) && item.sources.length <= 128 &&
    item.sources.every((s) => typeof s === 'string' && s.length <= 200)
  const numbered = (rows) => rows.map(([i, item]) => `${i}. ${JSON.stringify(item)}`).join('\n')

  // The program swaps a table's short ID for the filing values behind it, which
  // no table lists: a checker is shown the IDs the writer cited.
  const asCited = new WeakMap()
  const shown = (item) => asCited.has(item) ? { ...item, sources: asCited.get(item) } : item

  // The program's own corrections applied to the claims: citations, and the
  // sentence itself when a placeholder in it became a figure.
  const mergeFixes = (items, fixes, frozen = new Set(), onFix = () => {}) => {
    const out = items.slice()
    for (const fix of fixes || []) {
      const item = out[fix.claim]
      if (!item || frozen.has(item)) continue
      const next = { ...item, sources: fix.sources }
      for (const f of TEXT_FIELDS) if (typeof fix[f] === 'string') next[f] = fix[f]
      if (fix.expanded && !fix.replaced) asCited.set(next, [...new Set([...(asCited.get(item) || item.sources), ...fix.expanded])])
      out[fix.claim] = next
      onFix(fix, item)
    }
    return out
  }

  // --- the verifier -----------------------------------------------------------

  // A receipt: one verdict per claim sent. Small shape errors are read
  // leniently (a claim number given as a string, a fail without a reason);
  // a remark the verifier marks as not failing the sentence is a pass. A claim
  // left out, or named twice with different verdicts, is not passed.
  const remarkOnly = (x) => x.blocking === false || /不影响(通过|结论|核对)|non-blocking/i.test(String(x.problem || ''))
  const receiptOf = (reply, count) => {
    if (!reply || !Array.isArray(reply.results)) return null
    const verdicts = new Map()
    for (const row of reply.results) {
      if (!row || typeof row !== 'object') continue
      const claim = Number(row.claim)
      if (!Number.isInteger(claim) || claim < 0 || claim >= count) continue
      const ok = row.ok === true || (row.ok !== false && String(row.ok) === 'true') || (row.ok === false && remarkOnly(row))
      const problem = String(row.problem || '').trim() || '核验员判定这句没有被证据支撑'
      const against = { text: String(row.counter || '').trim(), sources: Array.isArray(row.counter_sources) ? row.counter_sources : [] }
      const counter = !ok && against.text && against.sources.length && validCitations(against) ? against : null
      const before = verdicts.get(claim)
      if (before && before.ok !== ok) verdicts.set(claim, { ok: false, problem: before.ok ? problem : before.problem })
      else if (!before) verdicts.set(claim, { ok, problem, ...(counter ? { counter } : {}) })
    }
    const issues = []
    const confirmed = new Set()
    for (const [claim, v] of verdicts) {
      if (v.ok) confirmed.add(claim)
      else issues.push({ claim, problem: v.problem, ...(v.counter ? { counter: v.counter } : {}) })
    }
    for (const x of Array.isArray(reply.issues) ? reply.issues : []) {
      if (x && typeof x === 'object' && String(x.problem || '').trim() && !remarkOnly(x)) issues.push({ claim: null, problem: String(x.problem) })
    }
    const missing = [...Array(count).keys()].filter((i) => !verdicts.has(i))
    return { issues, confirmed, missing }
  }

  // Two kinds of sentence, two standards. A fact says only what its sources say.
  // A sentence marked "view": true is the writer's own reading of the facts it
  // cites: free to infer and weigh, never to invent a premise. Its figures and
  // citations go through the program like any other sentence's.
  const VIEW = 'A claim marked "view": true is your own interpretation, the part a reader cannot get from the tables: what drives a result, which facts confirm or strain each other, what matters most, what would show it wrong. It may infer, weigh and take a side; the mark already says it is yours, so open with the point itself, not with a label such as "view" or "analysis", in one or two sentences. Cite every fact it rests on, keep its figures to those sources, never put it in the mouth of the company or a filing, and do not forecast a price. In a claim without the mark, state no cause the evidence does not state.'
  // A figure no source prints: the writer shows the sum and the program does it again.
  const CALC = 'A figure you work out yourself from cited ones (a sum, a difference, a share, a ratio, "less than 1% of revenue") comes with its calculation in "calc", made of the figures as the cited sources give them: "calc": ["59.53 + 34.81 = 94.34 亿美元", "94.34 / 91.83 - 1 = 2.7%"]. The program does each sum again. A figure the sources already give needs none, nor does a change of unit.'
  const VERIFY_CALC = 'A claim\'s "calc" is the writer\'s own arithmetic, which the program has done again: judge only whether it works out what the sentence says it is.'
  const EMPTY_LABEL = /^(?:我的|研究员)?(?:视角|看法|解读|读数|观点|分析|判断|推断)[：:]\s*/
  const VERIFY_VIEW = 'A claim marked "view": true is the writer\'s own interpretation and is held to another standard: pass it when the facts it rests on are supported and the conclusion reasonably follows, even though no source states that conclusion. Fail it when a premise is wrong or uncited, when the evidence gives a different reason or contradicts it, when it presents a guess as something the company said, when it takes a part for the whole, or when the conclusion does not follow. A claim without the mark gets none of this latitude: its figures, period, scope (which company, segment or part) and direction must all be what its sources say.'

  // The last word on a reading whose facts are right: the reader gets both sides.
  const VERIFY_COUNTER = 'When every figure, period, source and premise of a "view": true claim is right and only its conclusion is open to dispute, it is not deleted: the reader gets it together with the evidence against it. Return it as "ok": false with "counter", one Chinese sentence stating that evidence and nothing else, and "counter_sources", the IDs in the material it comes from. Never give a counter for a claim with a wrong figure, period, source or premise.'

  const VERIFY_ASK = (label) => `Check the draft "${label}" below claim by claim: does each cited paragraph or value really support the sentence; does any sentence go beyond the evidence (causes, forecasts, comparisons without a source); does any number disagree with the evidence above; does any sentence contradict the passed sentences listed as context? Every cited ID exists: the program has looked each one up, and may show a table's short ID as the filing values it stands for, so never fail a sentence because its ID is not in the material. The program has already found the problems listed; confirm or add to them.`
  const worked = (rows) => rows.some(([, item]) => item && Array.isArray(item.calc) && item.calc.length)
  const marked = (rows) => rows.some(([, item]) => item && item.view === true)

  // Verify `rows` ([index, item] pairs). The verifier sees them numbered 0..n-1;
  // results come back keyed by the original index. A reply with no results is
  // sent once more; a reply that leaves claims out is asked again for those
  // claims only. A claim still without a verdict is reported in `missing`.
  // unit: {label, evidence, supplementText?, verifyAsk?, verifyContext?, verifier?, readers?}
  const verifyOnce = async (unit, rows, programIssues, round, extra, context, reader) => {
    // Only after a revision: the writer first gets to answer the objection.
    const disputable = (subset) => Boolean(unit.disputes) && round > 1 && marked(subset)
    const send = (subset, issues, tries) => {
      const prompt = `${unit.evidence}${unit.supplementText || ''}\n${taskNote({
        goal: `${unit.verifyAsk || VERIFY_ASK(unit.label)}${marked(subset) ? ` ${VERIFY_VIEW}` : ''}${worked(subset) ? ` ${VERIFY_CALC}` : ''}${disputable(subset) ? ` ${VERIFY_COUNTER}` : ''}`,
        deliverable: `{"results": [{"claim": <index>, "ok": true|false, "problem"${disputable(subset) ? ', "counter"?, "counter_sources"?' : ''}}], "issues": [{"problem"}]}`,
        acceptance: '每句恰好一个结论；只核事实和引用，不评价文笔；不通过的写出依据',
      })}\nThe material above is the evidence the writer had.${unit.verifyContext ? `\n${unit.verifyContext}` : ''}${context ? `\n## 已通过的句子（只作对照，不用核）\n${context}` : ''}\n## 草稿（第 ${round} 稿）\n${subset.map(([, item], k) => `${k}. ${JSON.stringify(shown(item))}`).join('\n')}\n## 程序发现的问题\n${JSON.stringify(issues)}\nReturn {"results": [{"claim": 0, "ok": true, "problem": ""}, ...], "issues": []}: one result for every claim above, in order. "issues" holds only problems of the part as a whole (something missing). List as not ok only problems that make a sentence wrong.`
      const opts = roleOf('verifier', { label: `Verify ${unit.label}${round > 1 ? ' (revised)' : ''}${reader ? ' (second reader)' : ''}`, schema: VERDICT, timeout: 240, ...(unit.verifier || {}), ...extra })
      return tries === 1
        ? agentResult(prompt, opts).then((r) => ({ value: r.ok ? receiptOf(r.value, subset.length) : null, tries: 2 }), () => ({ value: null, tries: 2 }))
        : attempt(prompt, opts, (reply) => receiptOf(reply, subset.length))
    }
    const localIssues = (subset) => programIssues
      .filter((x) => x.claim == null || subset.some(([i]) => i === x.claim))
      .map((x) => x.claim == null ? x : { ...x, claim: subset.findIndex(([i]) => i === x.claim) })
    const first = await send(rows, localIssues(rows))
    const receipt = first.value
    if (!receipt) return null
    const issues = receipt.issues.map((x) => x.claim == null ? x : { ...x, claim: rows[x.claim][0] })
    const confirmed = new Set([...receipt.confirmed].map((k) => rows[k][0]))
    let missing = receipt.missing.map((k) => rows[k][0])
    if (missing.length && first.tries < 2) {
      const subset = rows.filter(([i]) => missing.includes(i))
      const again = (await send(subset, localIssues(subset), 1)).value
      if (again) {
        for (const x of again.issues) issues.push(x.claim == null ? x : { ...x, claim: subset[x.claim][0] })
        for (const k of again.confirmed) confirmed.add(subset[k][0])
        missing = again.missing.map((k) => subset[k][0])
      }
    }
    return { issues, confirmed, missing }
  }

  // `unit.readers: 2` has two verifiers read the first draft at the same time,
  // neither knowing of the other. One reader misses errors that a second one
  // with the same instructions finds, so a claim passes only when no reader
  // objects. A reader that does not answer leaves the other's verdicts standing.
  const verify = async (unit, rows, programIssues = [], round = 1, extra = {}, context = '') => {
    const readers = round === 1 ? unit.readers || 1 : 1
    const receipts = (await Promise.all([...Array(readers).keys()]
      .map((k) => verifyOnce(unit, rows, programIssues, round, extra, context, k)))).filter(Boolean)
    if (receipts.length < 2) return receipts[0] || null
    const objections = new Map()
    for (const x of receipts.flatMap((r) => r.issues)) {
      if (x.claim != null) objections.set(x.claim, objections.has(x.claim) ? { ...objections.get(x.claim), problem: `${objections.get(x.claim).problem}；另一位核验员：${x.problem}` } : x)
    }
    const confirmed = new Set(rows.map(([i]) => i).filter((i) => !objections.has(i) && receipts.some((r) => r.confirmed.has(i))))
    return {
      issues: [...objections.values(), ...receipts[0].issues.filter((x) => x.claim == null)],
      confirmed,
      missing: rows.map(([i]) => i).filter((i) => !objections.has(i) && !confirmed.has(i)),
    }
  }

  // --- revisions ----------------------------------------------------------------

  const REVISE = (fields) => `## 修改任务（以此为准：只交回改动，不要重交整稿）\nFix exactly what the problems above name, under the same rules. Only the claims listed under 待修改 may change; the others passed the checks and stay as they are. Return {"fixes": [...]}, one entry per change:\n- {"index": n, ${fields}} replaces claim n with its corrected version;\n- {"index": n, "drop": true} deletes claim n when the evidence cannot support it;\n- {"index": null, ${fields}} adds what a problem without a claim number says is missing, or what the supplementary evidence now lets you write.\nWork only from the material in this message. When the evidence for a fix is not there, drop the claim or leave the missing item out.`

  // A revision lists only its changes: {index, ...corrected item} replaces a
  // failed claim, {index, drop: true} deletes one, {index: null, ...item} adds
  // what a whole-part problem or the supplement covers. Claims not in `open`
  // passed and are frozen: a change to one is ignored.
  const applyFixes = (unit, reply, open) => {
    if (!reply || !Array.isArray(reply.fixes)) return null
    const field = unit.field || 'text'
    const items = unit.items.slice(), dropped = new Set(), added = []
    for (const fix of reply.fixes) {
      if (!fix || typeof fix !== 'object') continue
      const { index, drop, ...item } = fix
      const at = Number.isInteger(index) && index >= 0 && index < items.length ? index : null
      if (at !== null && !open.has(at)) continue
      if (drop === true) { if (at !== null) dropped.add(at); continue }
      if (typeof item[field] !== 'string' || !item[field].trim() || !Array.isArray(item.sources)) continue
      // A rewording changes no claim's kind: a fact that failed does not pass
      // as a reading, nor a reading as a fact.
      if (at !== null) {
        const { view, ...rest } = item
        items[at] = { ...(items[at].calc ? { calc: items[at].calc } : {}), ...rest, ...(items[at].view === true ? { view: true } : {}), ...(unit.keep ? unit.keep(items[at], item) : {}) }
      }
      else if (!unit.mayAdd || unit.mayAdd(item, items.concat(added))) added.push(item)
    }
    // The writer's own deletions are not failures: the delivered part is still
    // fully checked. They are listed apart from what the checks removed.
    unit.q.withdrawn = [...(unit.q.withdrawn || []), ...[...dropped].map((i) => note(unit, items[i]))]
    // Additions never take a part past its own size: what was kept comes first.
    const kept = items.filter((_, i) => !dropped.has(i))
    return kept.concat(added.slice(0, Math.max(0, (unit.max || 14) - kept.length)))
  }
  const note = (unit, item, more = {}) => ({
    section: unit.key, ...(item.base_id ? { base_id: item.base_id } : {}), text: textOf(item).length > 400 ? textOf(item).slice(0, 400) + '…' : textOf(item), ...more,
  })
  const remove = (unit, item, reason) => unit.q.removed.push(note(unit, item, { reason }))

  // The program check of a whole part, its corrections applied to every claim
  // that is not frozen. `ok` is false when the program gave no answer.
  const programCheck = async (unit, frozen = new Set()) => {
    const report = (await unit.check(unit.items)) || { ok: false }
    unit.items = mergeFixes(unit.items, report.fixes, frozen, (fix, item) => {
      if (fix.replaced) unit.q.autofixed.push({ section: unit.key, ...(item.base_id ? { base_id: item.base_id } : {}), replaced: fix.replaced })
      if (fix.expanded) unit.q.expanded += 1
    })
    return { issues: (report.issues || []).slice(), ok: report.ok !== false }
  }

  // A reading the verifier still disputes, with every fact right, stays with
  // the evidence against it, once the program accepts that evidence's own
  // figures and sources. Otherwise it goes like any other failed claim.
  const attachCounters = async (unit, rows, issues, bad) => {
    const field = unit.field || 'text'
    const open = rows.map(([i, item]) => [i, item, issues.filter((x) => x.claim === i)])
      .filter(([, item, found]) => item.view === true && found.length === 1 && found[0].counter)
    if (!open.length) return
    const against = open.map(([, , [x]]) => ({ [field]: x.counter.text, sources: x.counter.sources }))
    const report = await unit.check(against)
    if (!report || report.ok === false) return
    const wrong = new Set((report.issues || []).map((x) => x.claim))
    const checked = mergeFixes(against, report.fixes)
    open.forEach(([i, item], k) => {
      if (wrong.has(k)) return
      unit.items[i] = { ...item, counter: { text: checked[k][field], sources: checked[k].sources } }
      bad.delete(i)
      unit.q.disputed = [...(unit.q.disputed || []), note(unit, item, { counter: checked[k][field] })]
    })
  }

  const freshRecord = () => ({ program: 0, verifier: 0, revised: false, removed: [], unchecked: [], uncovered: [], autofixed: [], expanded: 0 })

  // --- the gate -----------------------------------------------------------------
  // Takes a unit with its draft in `items` and leaves in it what may be
  // delivered (`items`), what passed the first time (`frozen`) and the record
  // (`q`: rounds, issues found, removed sentences and why, unchecked when the
  // verifier gave no usable receipt, in which case nothing is delivered).
  const verified = async (unit) => {
    unit.q = unit.q || freshRecord()
    const q = unit.q
    const field = unit.field || 'text'
    const passed = unit.onFirstPass || (() => {})
    const normalize = () => {
      if (unit.normalize) unit.normalize(unit)
      // "看法：……" says what the mark already says.
      for (const item of unit.items) if (item && item.view === true && typeof item[field] === 'string') item[field] = item[field].replace(EMPTY_LABEL, '')
    }
    normalize()
    q.original = unit.items.length

    // Round 1: the program check and the lookup of what the writer lacks run
    // together; then the verifier reads every claim.
    const [first, extra] = await Promise.all([programCheck(unit), unit.lookup ? unit.lookup(unit) : null])
    if (extra && extra.text) unit.supplementText = `\n${extra.text}`
    q.program = first.issues.length
    const rows1 = unit.items.map((item, i) => [i, item])
    const receipt = first.ok && rows1.length ? await verify(unit, rows1, first.issues, 1) : null
    q.rounds = [{ round: 1, sources: unit.items.map((r) => (r.sources || []).length), program: first.issues.length,
      verifier: receipt ? receipt.issues.length : null, checked_indexes: rows1.map(([i]) => i) }]
    if (!receipt) {
      // Nothing was checked: none of it is delivered.
      q.unchecked.push(unit.key)
      unit.items = []
      unit.frozen = new Set()
      passed(unit)
      return unit
    }
    q.verifier = receipt.issues.length
    const failures = [...first.issues, ...receipt.issues]
    const failing = new Set(failures.filter((x) => x.claim != null).map((x) => x.claim))
    const whole = failures.filter((x) => x.claim == null)
    // Passed both checks: frozen from here on.
    unit.frozen = new Set(unit.items.filter((_, i) => !failing.has(i) && receipt.confirmed.has(i)))
    // A claim the verifier never ruled on is checked again, not revised.
    const unruled = new Set(receipt.missing.filter((i) => !failing.has(i)))
    passed(unit)
    for (const problem of unit.absent ? unit.absent(unit.items) : []) whole.push({ claim: null, problem })

    const open = new Set(failing)
    let changed = false
    let unchanged = new Set()
    if (failing.size || whole.length || extra) {
      // Round 2: the writer fixes what failed, with what the program found
      // for its needs, in one reply; the claims that passed are context only.
      const listed = unit.items.map((item, i) => [i, item])
      const needs = unit.needs && unit.needs.length
        ? `\n## 你上一稿说缺少\n${JSON.stringify(unit.needs)}${extra ? '\n上面的补充证据是现有材料里能找到的相关内容。' : '\n现有材料里没有找到更多相关内容。'}` : ''
      const prompt = `${unit.write()}${extra ? `\n${extra.text}` : ''}\n## 你的上一稿（已通过的句子不要改）\n${numbered(listed.filter(([i]) => !open.has(i)))}\n## 待修改\n${numbered(listed.filter(([i]) => open.has(i))) || '（无，只需补写缺少的内容）'}\n## 核对发现的问题（程序和核验员）\n${JSON.stringify(failures.filter((x) => x.claim != null).concat(whole))}${needs}\n${REVISE(unit.fields || '"text", "sources", "view"?, "calc"?')}`
      const before = unit.items.slice()
      const writer = unit.writer || {}
      const revised = await ask(prompt, roleOf(writer.agentType, { label: `Revise ${unit.label}`, timeout: 360, ...writer, schema: FIXES }), (reply) => {
        if (unit.onRevision) unit.onRevision(reply)
        return applyFixes(unit, reply, open)
      })
      if (unit.supplement) unit.supplement.used = Boolean(revised && extra)
      if (revised) {
        unit.items = revised
        normalize()
        q.revised = true
        changed = true
      } else {
        // No usable revision: the failed claims go.
        unit.items = unit.items.filter((item, i) => {
          if (!failing.has(i)) return true
          remove(unit, item, failures.filter((x) => x.claim === i).map((x) => x.problem).join('；'))
          return false
        })
      }
      // A failed claim the writer returned word for word is removed anyway.
      const failedText = new Set(before.filter((_, i) => failing.has(i)).map((x) => JSON.stringify(x)))
      unchanged = new Set(unit.items.filter((x) => !unit.frozen.has(x) && failedText.has(JSON.stringify(x))))
    }
    if (changed || unruled.size) {
      const second = await programCheck(unit, unit.frozen)
      const bad = new Map()
      for (const x of second.issues) if (x.claim != null && unit.items[x.claim] && !unit.frozen.has(unit.items[x.claim])) bad.set(x.claim, [...(bad.get(x.claim) || []), x.problem])
      unit.items.forEach((item, i) => { if (unchanged.has(item) && !bad.has(i)) bad.set(i, ['修改稿没有改正这句']) })
      // The verifier reads only what changed (or was never ruled on) and
      // could still be kept; the passed claims come along as context.
      const rows2 = unit.items.map((item, i) => [i, item]).filter(([i, item]) => !unit.frozen.has(item) && !bad.has(i))
      const context = unit.items.filter((item) => unit.frozen.has(item)).map((item) => `- ${JSON.stringify(item)}`).join('\n')
      const receipt2 = rows2.length && second.ok ? await verify(unit, rows2, [], 2, {}, context) : rows2.length ? null : { issues: [], confirmed: new Set(), missing: [] }
      q.rounds.push({ round: 2, sources: unit.items.map((r) => (r.sources || []).length), program: second.issues.length,
        verifier: receipt2 ? receipt2.issues.length : null, checked_indexes: rows2.map(([i]) => i) })
      for (const [i] of rows2) {
        if (!receipt2) { bad.set(i, ['核验员未返回有效回执']); continue }
        const problems = receipt2.issues.filter((x) => x.claim === i).map((x) => x.problem)
        if (problems.length) bad.set(i, problems)
        else if (!receipt2.confirmed.has(i)) bad.set(i, ['核验员没有给出结论'])
      }
      if (!receipt2 && rows2.length) q.unchecked.push(unit.key)
      if (receipt2 && unit.disputes) await attachCounters(unit, rows2, receipt2.issues, bad)
      // What the checklist still lacks is pending; what the verifier adds about
      // the part as a whole is a note for the reader, not a missing item.
      q.uncovered = second.issues.filter((x) => x.claim == null).map((x) => x.problem)
      q.notes = [...receipt.issues, ...(receipt2 ? receipt2.issues : [])].filter((x) => x.claim == null).map((x) => x.problem)
      unit.items = unit.items.filter((item, i) => {
        if (!bad.has(i)) return true
        remove(unit, item, bad.get(i).join('；'))
        return false
      })
    } else {
      q.uncovered = first.issues.filter((x) => x.claim == null).map((x) => x.problem)
      q.notes = receipt.issues.filter((x) => x.claim == null).map((x) => x.problem)
    }
    return unit
  }

  // Goes back to the main agent with every checked result: what it adds to it
  // in its own reply has been through no check.
  const HOW_TO_REPORT = 'Every sentence here was checked against its sources by the program and an independent verifier. Give them to the user as written, with their [n] sources; you may leave sentences out or group them, not reword figures. A figure, calculation or claim you add yourself was not checked: leave it out, or put it under its own heading that says it was not checked.'

  Object.defineProperty(globalThis, 'gate', {
    value: Object.freeze({
      HOW_TO_REPORT, VIEW, CALC,
      roles: Object.freeze(roles), roleOf, attempt, ask, taskNote,
      STATUS, claimsSchema, VERDICT, FIXES, list, strings,
      validCitations, textOf, numbered, mergeFixes, receiptOf, verify, REVISE, applyFixes, freshRecord, verified,
    }),
    writable: false, configurable: false,
  })
})()
