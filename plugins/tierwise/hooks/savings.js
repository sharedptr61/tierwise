// tierwise's savings accounting. Pure functions over plain JSON, so tests can drive them directly.
//
// Measured: every request the session makes (main session and every subagent), priced at list price for
// the model that served it, from the usage the API reported. On a subscription this is usage of your plan's
// limits expressed in dollars, not a bill.
//
// Estimated: what the same work would have cost done in ONE session on one model, given as a range.
//   low  = the same tokens at that model's prices, without each subagent's start-up context and without
//          Tierwise's reviews, which a plain session would not run
//   high = the same with the reviews, plus what one growing session really pays: each subagent request
//          re-reads the main context, and what subagents read and wrote stays in context for every later
//          main request.
// Not modelled: Tierwise's own instructions in the main session, and a different model's thinking length,
// retries or success rate.

// USD per million tokens: input, output, cache read. Claude API list prices, as published on PRICES_AS_OF.
// Fast mode costs double and is not told apart here.
export const PRICES = {
  'fable-5-2': [8, 40, 0.2],
  'fable-5-1': [10, 50, 0.25],
  'fable-5': [10, 50, 1],
  'mythos-5-2': [8, 40, 0.2],
  'mythos-5-1': [10, 50, 0.25],
  'mythos-5': [10, 50, 1],
  'opus-5-6': [4, 20, 0.2],
  'opus-5-5': [4, 20, 0.2],
  'opus-5': [5, 25, 0.5],
  'opus-4-8': [5, 25, 0.5],
  'opus-4-7': [5, 25, 0.5],
  'opus-4-6': [5, 25, 0.5],
  'opus-4-5': [5, 25, 0.5],
  'opus-4-1': [15, 75, 1.5],
  'opus-4': [15, 75, 1.5],
  'sonnet-5-6': [2, 10, 0.1],
  'sonnet-5-5': [2, 10, 0.1],
  'sonnet-5': [2, 10, 0.2],
  'sonnet-4-6': [3, 15, 0.3],
  'sonnet-4-5': [3, 15, 0.3],
  'sonnet-4': [3, 15, 0.3],
  'haiku-5-5': [0.1, 0.5, 0.01],
  'haiku-4-5': [1, 5, 0.1],
}
export const HAIKU_OVER_100K = [0.5, 2.5, 0.05] // Haiku 5.5 only
export const PRICES_AS_OF = '2026-12-24'
const EVALUATION = 'https://github.com/sharedptr61/tierwise/blob/main/docs/evaluation.md'
export const NAMES = { fable: 'Fable', mythos: 'Mythos', opus: 'Opus', sonnet: 'Sonnet', haiku: 'Haiku' }
// The current version of each family: what an estimate uses, and the price of a version not listed above.
const LATEST = { fable: 'fable-5-2', mythos: 'mythos-5-2', opus: 'opus-5-6', sonnet: 'sonnet-5-6', haiku: 'haiku-5-5' }

// Family, major and minor version in any provider's form of a model ID. A date (-20250514) is not a version.
const MODEL = /(fable|mythos|opus|sonnet|haiku)(?:-(\d{1,2})(?!\d)(?:[-.]([1-9]\d?)(?!\d))?)?/
const CLAUDE_MODEL = new RegExp(`claude-${MODEL.source}`)

// 'claude-opus-5-6' -> 'opus-5-6'; an ID that names no Claude family -> 'other'.
function modelKey(id) {
  const s = String(id ?? '')
  const m = CLAUDE_MODEL.exec(s) ?? MODEL.exec(s) // a gateway route such as haiku-proxy/claude-opus-5-6 is Opus
  return m ? m.slice(1).filter(Boolean).join('-') : 'other'
}

export function family(key) {
  return key.split('-')[0]
}

function pricedAs(key) {
  return Object.hasOwn(PRICES, key) ? key : LATEST[family(key)]
}

// 'opus-5-6' -> 'Opus 5.6'
function modelName(key) {
  const [fam, ...version] = key.split('-')
  return [NAMES[fam] ?? fam, version.join('.')].filter(Boolean).join(' ')
}

export function parts(u = {}) {
  const w1 = u.ephemeral_1h_input_tokens ?? 0
  const written = u.cache_creation_input_tokens ?? (u.ephemeral_5m_input_tokens ?? 0) + w1
  return {
    input: u.input_tokens ?? 0,
    read: u.cache_read_input_tokens ?? 0,
    write5m: Math.max(written - w1, 0),
    write1h: w1,
    output: u.output_tokens ?? 0,
  }
}

const ZERO = () => ({ input: 0, read: 0, write5m: 0, write1h: 0, output: 0 })

function add(a, b) {
  for (const k of Object.keys(a)) a[k] += b[k]
  return a
}

export function tokens(p) {
  return p.input + p.read + p.write5m + p.write1h + p.output
}

// writeMult undefined: bill writes as recorded (5-minute 1.25x, 1-hour 2x); a number: bill all writes at it.
// `key` is a model key, or a bare family for its current version.
export function cost(p, key, writeMult) {
  const priced = pricedAs(key)
  if (!priced) return 0
  const prompt = p.input + p.read + p.write5m + p.write1h
  const [i, o, r] = priced === 'haiku-5-5' && prompt > 100_000 ? HAIKU_OVER_100K : PRICES[priced]
  const writes = writeMult === undefined ? p.write5m * 1.25 + p.write1h * 2 : (p.write5m + p.write1h) * writeMult
  return (p.input * i + p.read * r + writes * i + p.output * o) / 1e6
}

export function newTally() {
  return {
    requests: 0,
    mainModel: undefined,
    mainSteps: 0,
    mainCtx: 0,
    main: {}, // tokens per model key
    byModel: {},
    byRole: {},
    agents: {},
    agentTypes: {},
  }
}

// Record one request. agentId undefined means the main session. Returns a new tally (input untouched).
export function addStep(tally, { agentId, model, usage }) {
  if (tokens(parts(usage)) === 0) return tally // a placeholder, such as after an API error, not a served request
  const t = JSON.parse(JSON.stringify(tally))
  const p = parts(usage)
  const key = modelKey(model)
  const c = cost(p, key)
  const n = tokens(p)
  t.requests += 1
  const m = (t.byModel[key] ??= { requests: 0, cost: 0, tokens: 0, output: 0 })
  m.requests += 1
  m.cost += c
  m.tokens += n
  m.output += p.output
  const role = agentId ? (t.agentTypes[agentId] ?? 'other agent') : 'main session'
  const r = (t.byRole[role] ??= { requests: 0, cost: 0, tokens: 0 })
  r.requests += 1
  r.cost += c
  r.tokens += n
  if (!agentId) {
    t.mainModel = key
    t.mainSteps += 1
    t.mainCtx = p.input + p.read + p.write5m + p.write1h
    add((t.main[key] ??= ZERO()), p)
    return t
  }
  const a = (t.agents[agentId] ??= {
    requests: 0,
    rest: ZERO(),
    content: 0,
    mainModelAtStart: t.mainModel,
    mainCtxAtStart: t.mainCtx,
    mainStepsAtEnd: t.mainSteps,
  })
  if (a.requests === 0) {
    a.rest.output += p.output // its start-up prompt is what one session would not have needed
  } else {
    add(a.rest, p)
    a.content += p.write5m + p.write1h
  }
  a.content += p.output
  a.requests += 1
  a.mainStepsAtEnd = t.mainSteps
  return t
}

// Add one priced request to a per-task usage record, { taskId: { cost, tokens, requests } }, which the mod
// keeps in .tierwise/usage.json for the spawn guard's task budget. Returns a new record (input untouched).
export function addTaskUsage(record, taskId, { model, usage }) {
  const isRecord = (x) => x !== null && typeof x === 'object' && !Array.isArray(x)
  const r = isRecord(record) ? JSON.parse(JSON.stringify(record)) : {}
  const p = parts(usage)
  const prev = isRecord(r[taskId]) ? r[taskId] : {}
  r[taskId] = {
    cost: (Number(prev.cost) || 0) + cost(p, modelKey(model)),
    tokens: (Number(prev.tokens) || 0) + tokens(p),
    requests: (Number(prev.requests) || 0) + 1,
  }
  return r
}

export function nameAgent(tally, agentId, type) {
  const t = JSON.parse(JSON.stringify(tally))
  t.agentTypes[agentId] = type
  return t
}

// What the main session paid for cache writes on average, as a multiple of the input price.
function writeMultiplier(p) {
  const w = p.write5m + p.write1h
  return w ? (p.write5m * 1.25 + p.write1h * 2) / w : 2
}

// The principal also debugs, but its reviews are the usual case; leaving it out errs towards a smaller saving.
const REVIEWERS = ['tierwise:reviewer', 'tierwise:security-reviewer', 'tierwise:principal']

export function summarize(t) {
  const measured = {
    cost: Object.values(t.byModel).reduce((s, m) => s + m.cost, 0),
    tokens: Object.values(t.byModel).reduce((s, m) => s + m.tokens, 0),
    requests: t.requests,
  }
  const agents = Object.values(t.agents)
  const workers = Object.entries(t.agents).filter(([id]) => !REVIEWERS.includes(t.agentTypes[id])).map(([, a]) => a)
  const main = Object.values(t.main).reduce(add, ZERO())
  const sameTokens = (list) => tokens(main) + list.reduce((s, a) => s + tokens(a.rest), 0)
  const extra = (a) => a.requests * a.mainCtxAtStart + a.content * Math.max(t.mainSteps - a.mainStepsAtEnd, 0)
  const oneSessionExtra = agents.reduce((s, a) => s + extra(a), 0)
  const W = writeMultiplier(main)
  const baselines = {}
  for (const fam of ['opus', 'fable']) {
    // Work done while the main session ran this family keeps the version it ran; other work gets the current one.
    const as = (key) => (key && family(key) === fam ? key : LATEST[fam])
    const same = (list) =>
      Object.entries(t.main).reduce((s, [key, p]) => s + cost(p, as(key)), 0) +
      list.reduce((s, a) => s + cost(a.rest, as(a.mainModelAtStart), W), 0)
    const low = same(workers)
    const high = same(agents) + agents.reduce((s, a) => s + extra(a) * PRICES[pricedAs(as(a.mainModelAtStart))][2], 0) / 1e6
    const versions = [...new Set([...Object.keys(t.main), ...agents.map((a) => a.mainModelAtStart)].map(as))]
    baselines[fam] = { versions, low, high, savingLow: low - measured.cost, savingHigh: high - measured.cost }
  }
  return {
    measured,
    byModel: t.byModel,
    byRole: t.byRole,
    agentCount: agents.length,
    unpriced: Object.keys(t.byModel).some((key) => !pricedAs(key)),
    mainFamily: t.mainModel && family(t.mainModel),
    tokensOneSession: { low: sameTokens(workers), high: sameTokens(agents) + oneSessionExtra },
    baselines,
  }
}

// What the savings history (bin/savings) keeps of a session.
export function historyEntry(s) {
  const range = (b) => [b.low, b.high]
  const { opus, fable } = s.baselines
  return { ...s.measured, comparable: !s.unpriced, opus: range(opus), fable: range(fable) }
}

export function money(x) {
  return x >= 100 ? `$${x.toFixed(0)}` : `$${x.toFixed(2)}`
}

export function compact(n) {
  return n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}K` : `${Math.round(n)}`
}

// The verdict against one baseline, never rounding a loss into a saving.
export function verdict(b) {
  const pct = (s, base) => (base > 0 ? Math.round((s / base) * 100) : 0)
  const lo = pct(b.savingLow, b.low)
  const hi = pct(b.savingHigh, b.high)
  const range = (x, y) => (x === y ? `~${x}%` : `${Math.min(x, y)}–${Math.max(x, y)}%`)
  if (lo >= 0 && hi >= 0) return `saves ${range(lo, hi)}`
  if (lo < 0 && hi < 0) return `costs ${range(-lo, -hi)} more`
  return `from ${-Math.min(lo, hi)}% more to ${Math.max(lo, hi)}% less`
}

// The families Tierwise is compared with, the main session's own first.
function compared(s) {
  return s.mainFamily === 'fable' ? ['fable', 'opus'] : ['opus', 'fable']
}

// Without agents the session is its own one-model baseline, so there is nothing to compare yet.
function undelegated(s, fam) {
  return s.agentCount === 0 && fam === s.mainFamily
}

function span(low, high, format) {
  const [a, b] = [format(low), format(high)]
  return a === b ? a : `${a}–${b}`
}

const UNKNOWN = 'a model was not recognised' // it counts as $0, so any saving would be overstated

export function statusLine(s) {
  if (!s.measured.requests) return undefined
  if (s.unpriced) return `Tierwise ${money(s.measured.cost)} measured · no comparison: ${UNKNOWN}`
  const parts = compared(s).map((fam) => {
    const b = s.baselines[fam]
    return undelegated(s, fam) ? 'no delegation yet' : `all-${NAMES[fam]} est. ${span(b.low, b.high, money)}, ${verdict(b)}`
  })
  return [`Tierwise ${money(s.measured.cost)} measured`, ...parts].join(' · ')
}

// Tierwise and each one-model estimate side by side, as aligned lines of text.
function comparisonTable(s) {
  const tokenRange = span(s.tokensOneSession.low, s.tokensOneSession.high, compact)
  const rows = [
    ['', 'Cost', 'Tokens', 'Result for Tierwise'],
    ['Tierwise (measured)', money(s.measured.cost), compact(s.measured.tokens), ''],
    ...compared(s).map((fam) => {
      const b = s.baselines[fam]
      const versions = b.versions.map((key) => key.split('-').slice(1).join('.')).filter(Boolean).join('/')
      const name = `all-${NAMES[fam]}${versions && ` ${versions}`}${fam === s.mainFamily ? ' (main)' : ''}`
      const result = s.unpriced ? `unknown: ${UNKNOWN}` : undelegated(s, fam) ? 'no delegation yet' : verdict(b)
      return [name, span(b.low, b.high, money), tokenRange, result]
    }),
  ]
  const widths = rows[0].map((_, i) => Math.max(...rows.map((r) => r[i].length)))
  return rows.map((r) => `  ${r.map((cell, i) => cell.padEnd(widths[i])).join('  ')}`.trimEnd())
}

// The panel, as lines of text. `strong` marks headings, `dim` marks notes.
export function panelLines(s) {
  const lines = [
    { text: 'Tierwise savings · this session', strong: true },
    { text: `List-price equivalent (prices of ${PRICES_AS_OF}). On a subscription this is usage of your plan's limits, not a bill.`, dim: true },
  ]
  if (!s.measured.requests) return [...lines, { text: 'No requests recorded yet.', dim: true }]
  const m = s.measured
  lines.push({ text: '' }, { text: `Measured: ${money(m.cost)} · ${compact(m.tokens)} tokens · ${m.requests} requests`, strong: true })
  lines.push({ text: 'By model', strong: true })
  const models = Object.entries(s.byModel).sort((a, b) => b[1].cost - a[1].cost)
  for (const [key, x] of models) {
    const share = m.cost ? x.cost / m.cost : 0
    const bar = '█'.repeat(Math.round(share * 12)).padEnd(12, '·')
    lines.push({
      text: `  ${modelName(key).padEnd(10)} ${money(x.cost).padStart(7)}  ${bar} ${Math.round(share * 100)}% of cost · ${compact(x.tokens)} tokens (${Math.round((x.tokens / m.tokens) * 100)}%) · ${x.requests} req`,
    })
  }
  for (const [key] of models) {
    const priced = pricedAs(key)
    if (!priced) {
      lines.push({ text: `  ${key}: model not recognised, counted at $0, so savings cannot be stated.`, dim: true })
    } else if (priced !== key) {
      lines.push({ text: `  ${modelName(key)}: version not in the price list, priced as ${modelName(priced)}.`, dim: true })
    }
  }
  lines.push({ text: 'By agent', strong: true })
  for (const [role, x] of Object.entries(s.byRole).sort((a, b) => b[1].cost - a[1].cost)) {
    lines.push({ text: `  ${role.padEnd(26)} ${money(x.cost).padStart(7)} · ${compact(x.tokens)} tokens · ${x.requests} req` })
  }
  lines.push(
    { text: '' },
    { text: 'Compared with one model doing the same work, in one session (estimated)', strong: true },
    ...comparisonTable(s).map((text) => ({ text })),
    { text: '  Speed and quality are not measured in a session. The published evaluation compares both:', dim: true },
    { text: `  ${EVALUATION}`, dim: true },
    { text: '  By week and by project: /tierwise-savings history', dim: true },
  )
  lines.push(
    { text: '' },
    { text: 'How the estimate works', strong: true },
    { text: '  Low end: without Tierwise\'s reviews, which a plain session would not run, and without the start-up', dim: true },
    { text: '  context of each subagent. The other tokens are counted at that model\'s prices.', dim: true },
    { text: '  On small tasks a plain session costs less than that: it also skips Tierwise\'s instructions.', dim: true },
    { text: '  High end: reviews included, and also what one growing session re-reads: the main context for each', dim: true },
    { text: '  subagent request, and everything subagents read and wrote, again on every later request.', dim: true },
    { text: `  Versions: the main session's own, or else the current one (${modelName(LATEST.opus)}, ${modelName(LATEST.fable)}).`, dim: true },
    { text: '  Not modelled: another model\'s thinking length, retries or success rate.', dim: true },
  )
  return lines
}
