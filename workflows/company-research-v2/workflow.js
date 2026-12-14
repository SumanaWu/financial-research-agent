export const meta = { name: 'company-research-v2', description: 'SEC point-in-time company research: programs collect, calculate and seal; three evidence analysts write the narrative in parallel' }

const CLAIMS = {
  type: 'object',
  properties: {
    claims: {
      type: 'array',
      maxItems: 12,
      items: {
        type: 'object',
        properties: {
          text: { type: 'string', minLength: 1, maxLength: 600 },
          sources: { type: 'array', minItems: 1, maxItems: 6, items: { type: 'string', minLength: 1 } },
        },
        required: ['text', 'sources'],
      },
    },
  },
  required: ['claims'],
}

const TASKS = {
  business: {
    label: 'Business',
    ask: 'Describe what the company does: segments, products and services, customers, geography and business model, as stated in the latest annual filing. Read the "business" section first; use "mdna" for segment detail. 4-8 claims.',
  },
  trends: {
    label: 'Financial trends',
    ask: 'Explain the multi-year financial trends: revenue growth, margins, cash flow and capex, balance sheet. Base the numbers on metrics.json and observations.json (cite observation source_ids), and the explanations on "mdna" paragraphs. Do not compute new numbers. 4-8 claims.',
  },
  risks: {
    label: 'Risks',
    ask: 'Summarize the most material risks disclosed in the "risk" section and any risk visible in the financial data (for example rising liabilities or falling cash conversion). 4-8 claims.',
  },
}

phase('Prepare data')
const collected = await research('collect')
const prepared = await research('prepare')
const root = prepared.root
if (prepared.state === 'blocked') {
  const sealed = await research('finalize')
  return { status: 'blocked', collect: collected, prepare: prepared, finalize: sealed }
}

phase('Write analysis')
const focus = prepared.focus ? ` The user's research focus: "${prepared.focus}". Give it weight where the evidence allows.` : ''
const sections = Object.keys(TASKS)
const drafts = await parallel(sections.map((section) => () => agent(
  `Research folder: ${root}. Company: ${prepared.company || 'see snapshot.json'}; as-of date ${prepared.as_of}.${focus}\n` +
  `Task (${section}): ${TASKS[section].ask}\n` +
  'Write every claim in Simplified Chinese. Each claim cites one or more IDs that exist in the folder: paragraph IDs from evidence/*.json, observation source_ids, or accession numbers from sources.json. ' +
  'Return {"claims": [{"text": "...", "sources": ["..."]}]}.',
  { agentType: 'sec-analyst', label: TASKS[section].label, schema: CLAIMS },
)))

const analysis = {}
sections.forEach((section, i) => { if (drafts[i] && Array.isArray(drafts[i].claims)) analysis[section] = drafts[i].claims })

phase('Seal delivery')
const sealed = await research('finalize', { analysis })
return {
  status: sealed.state,
  errors: sealed.errors,
  gaps: sealed.gaps,
  claims: sealed.claims,
  dropped: sealed.dropped,
  timings_s: { collect: collected.wall_s, prepare: prepared.wall_s, finalize: sealed.wall_s },
}
