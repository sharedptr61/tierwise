import { expect, test } from 'claude-code/testing'
import bugfix from './fixtures/bugfix-run.js'
import planner from './fixtures/planner-run.js'
import { PRICES, addStep, addTaskUsage, cost, nameAgent, newTally, panelLines, parts, statusLine, summarize, verdict } from './savings.js'

function replay(run) {
  let t = newTally()
  for (const s of run.steps) {
    if (s.agentId && !(s.agentId in t.agentTypes)) t = nameAgent(t, s.agentId, s.agentType)
    t = addStep(t, s)
  }
  return summarize(t)
}

test('measured cost reproduces what Claude Code reported for real runs', async () => {
  for (const run of [planner, bugfix]) {
    const s = replay(run)
    expect(Math.abs(s.measured.cost - run.reportedCostUsd) < 0.001).toBe(true)
  }
})

test('model and role breakdowns add up to the total', async () => {
  const s = replay(planner)
  expect(Object.keys(s.byModel).sort()).toEqual(['fable-5-2', 'haiku-5-5', 'opus-5-5'])
  const byModel = Object.values(s.byModel).reduce((a, m) => a + m.cost, 0)
  const byRole = Object.values(s.byRole).reduce((a, r) => a + r.cost, 0)
  expect(Math.abs(byModel - s.measured.cost) < 1e-9).toBe(true)
  expect(Math.abs(byRole - s.measured.cost) < 1e-9).toBe(true)
  expect(Object.keys(s.byRole).sort()).toEqual(['main session', 'tierwise:planner', 'tierwise:scout'])
  expect(s.agentCount).toBe(2)
})

test('baseline ranges are ordered and the one-session end adds re-reads', async () => {
  for (const run of [planner, bugfix]) {
    const s = replay(run)
    for (const fam of ['opus', 'fable']) {
      const b = s.baselines[fam]
      expect(b.low <= b.high).toBe(true)
      expect(b.low > 0).toBe(true)
    }
    expect(s.baselines.fable.low > s.baselines.opus.low).toBe(true)
    expect(s.tokensOneSession.low <= s.tokensOneSession.high).toBe(true)
  }
})

test('a session with no subagents equals its own single-model baseline', async () => {
  const mainOnly = { steps: bugfix.steps.filter((s) => !s.agentId) }
  const s = replay(mainOnly)
  const b = s.baselines.opus
  expect(Math.abs(b.low - s.measured.cost) < 1e-9).toBe(true)
  expect(Math.abs(b.high - s.measured.cost) < 1e-9).toBe(true)
})

test('real runs: the Fable plan costs more than all-Opus, less than all-Fable', async () => {
  // Measured $1.30: Opus main session, Haiku scout, Fable planner.
  const s = replay(planner)
  expect(s.baselines.opus.savingLow < 0 && s.baselines.opus.savingHigh < 0).toBe(true)
  expect(s.baselines.fable.savingLow > 0 && s.baselines.fable.savingHigh > 0).toBe(true)
})

test('the status line always gives both families, the main one first', async () => {
  const main = bugfix.steps.filter((s) => !s.agentId)
  const as = (model) => run(main.map((s) => ({ ...s, model })))
  const lines: [string | undefined, string][] = [
    [statusLine(replay(planner)), '$1.30 measured · all-Opus est. $0.81–$0.87, costs 49–62% more · all-Fable est. $1.56–$1.62, saves 16–20%'],
    [statusLine(replay(bugfix)), '$0.37 measured · all-Opus est. $0.31–$0.41, from 20% more to 10% less · all-Fable est. $0.57–$0.73, saves 35–49%'],
    [statusLine(run(main)), '$0.31 measured · no delegation yet · all-Fable est. $0.57, saves ~45%'],
    [statusLine(as('claude-fable-5-2')), '$0.57 measured · no delegation yet · all-Opus est. $0.31, costs ~83% more'],
    [statusLine(as('claude-sonnet-5-6')), '$0.15 measured · all-Opus est. $0.31, saves ~50% · all-Fable est. $0.57, saves ~73%'],
  ]
  for (const [line, expected] of lines) expect(line).toBe(`Tierwise ${expected}`)
  expect(statusLine(summarize(newTally()))).toBe(undefined)
  // A model without a price makes the measured cost too low, so no saving may be claimed from it.
  const placeholder = run([{ model: 'claude-opus-5-6', usage: U }, { model: '<synthetic>', usage: {} }])
  expect(statusLine(placeholder)?.includes('no delegation yet')).toBe(true) // nothing was used, so nothing is missing
  const unknown = run([{ model: ARN, usage: U }])
  expect(statusLine(unknown)).toBe('Tierwise $0.00 measured · no comparison: a model was not recognised')
  expect(panelLines(unknown).filter((l) => l.text.endsWith('unknown: a model was not recognised')).length).toBe(2)
})

test('the panel compares Tierwise, all-Opus and all-Fable in one table', async () => {
  const lines = panelLines(replay(planner)).map((l) => l.text)
  const at = lines.indexOf('                       Cost         Tokens     Result for Tierwise')
  expect(at > 0).toBe(true)
  expect(lines.slice(at + 1, at + 6)).toEqual([
    '  Tierwise (measured)  $1.30        364K',
    '  all-Opus 5.5 (main)  $0.81–$0.87  350K–692K  costs 49–62% more',
    '  all-Fable 5.2        $1.56–$1.62  350K–692K  saves 16–20%',
    '  Speed and quality are not measured in a session. The published evaluation compares both:',
    '  https://github.com/sharedptr61/tierwise/blob/main/docs/evaluation.md',
  ])
  const rerouted = panelLines(run([
    { model: 'claude-opus-5-6', usage: U },
    { model: 'claude-opus-4-8', usage: U },
  ])).map((l) => l.text)
  expect(rerouted.some((l) => l.startsWith('  all-Opus 5.6/4.8 (main)') && l.endsWith('no delegation yet'))).toBe(true)
})

test('verdict wording never turns a loss into a saving', async () => {
  expect(verdict({ low: 10, high: 12, savingLow: -1, savingHigh: -2 })).toBe('costs 10–17% more')
  expect(verdict({ low: 10, high: 12, savingLow: 2, savingHigh: 4 })).toBe('saves 20–33%')
  expect(verdict({ low: 10, high: 12, savingLow: -1, savingHigh: 2 })).toBe('from 10% more to 17% less')
})

test('cache writes are billed by their lifetime, and long Haiku prompts at the higher rate', async () => {
  const p = parts({ input_tokens: 0, cache_creation_input_tokens: 1000, ephemeral_5m_input_tokens: 400, ephemeral_1h_input_tokens: 600, output_tokens: 0 })
  expect(Math.abs(cost(p, 'opus') - (400 * 1.25 + 600 * 2) * 4 / 1e6) < 1e-12).toBe(true)
  const long = parts({ input_tokens: 0, cache_read_input_tokens: 150_000, output_tokens: 1000 })
  expect(Math.abs(cost(long, 'haiku') - (150_000 * 0.05 + 1000 * 2.5) / 1e6) < 1e-12).toBe(true)
  expect(cost(parts({ output_tokens: 1000 }), 'unknown')).toBe(0)
})

test('recording never changes the tally it was given', async () => {
  const t = newTally()
  addStep(t, { model: 'claude-opus-5-5', usage: { output_tokens: 5 } })
  expect(t.requests).toBe(0)
})

test('the panel shows measured figures, both baselines and the method', async () => {
  const text = panelLines(replay(planner)).map((l) => l.text).join('\n')
  expect(text.includes('Measured: $1.30')).toBe(true)
  expect(text.includes('Compared with one model doing the same work')).toBe(true)
  expect(text.includes('tierwise:planner')).toBe(true)
  expect(text.includes('reviews included')).toBe(true)
  expect(panelLines(summarize(newTally())).at(-1)?.text).toBe('No requests recorded yet.')
})

test('task usage adds each priced request to its task and keeps the others', async () => {
  const step = { model: 'claude-opus-5-5', usage: { input_tokens: 1000, cache_read_input_tokens: 2000, output_tokens: 500 } }
  const price = cost(parts(step.usage), 'opus')
  const before = { t1: { cost: 1, tokens: 10, requests: 2 } }
  const once = addTaskUsage(before, 't2', step)
  expect(once.t1).toEqual({ cost: 1, tokens: 10, requests: 2 })
  expect(once.t2).toEqual({ cost: price, tokens: 3500, requests: 1 })
  const twice = addTaskUsage(once, 't1', step)
  expect(Math.abs(twice.t1.cost - (1 + price)) < 1e-12).toBe(true)
  expect(twice.t1.tokens).toBe(3510)
  expect(twice.t1.requests).toBe(3)
  expect(before).toEqual({ t1: { cost: 1, tokens: 10, requests: 2 } }) // never mutated
  expect(once.t1.requests).toBe(2)
})

test('task usage prices each request by its own model and starts over from a bad record', async () => {
  const usage = { output_tokens: 1000 }
  expect(addTaskUsage({}, 't', { model: 'claude-fable-5', usage }).t.cost).toBe(0.05)
  expect(addTaskUsage(undefined, 't', { model: 'claude-haiku-5', usage }).t.cost).toBe(0.0005)
  expect(addTaskUsage([], 't', { model: 'unknown', usage }).t).toEqual({ cost: 0, tokens: 1000, requests: 1 })
  expect(addTaskUsage({ t: 'junk' }, 't', { model: 'claude-opus-5-5', usage }).t.requests).toBe(1)
})

const near = (a, b) => Math.abs(a - b) < 1e-9
const U = { input_tokens: 10_000, cache_read_input_tokens: 50_000, output_tokens: 1000 }
const ARN = 'arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/a1b2'
const write1h = (n) => ({ cache_creation_input_tokens: n, ephemeral_1h_input_tokens: n })
const write5m = (n) => ({ cache_creation_input_tokens: n, ephemeral_5m_input_tokens: n })

function run(steps) {
  return summarize(steps.reduce((t, s) => addStep(t, s), newTally()))
}

test('each version is charged its own list price', async () => {
  const expected = {
    0.13: ['fable-5-2', 'mythos-5-2'],
    0.1625: ['fable-5-1', 'mythos-5-1'],
    0.2: ['fable-5', 'mythos-5'],
    0.07: ['opus-5-6', 'opus-5-5', 'opus-5-7'], // 5.7 is not listed: the current version's price
    0.1: ['opus-5', 'opus-4-8', 'opus-4-7', 'opus-4-6', 'opus-4-5@20251101'],
    0.3: ['opus-4-1', 'opus-4-20250514'],
    0.035: ['sonnet-5-6', 'sonnet-5-5'],
    0.04: ['sonnet-5'],
    0.06: ['sonnet-4-6', 'sonnet-4-5', 'sonnet-4'],
    0.002: ['haiku-5-5'],
    0.02: ['haiku-4-5-20251001'],
  }
  const wrong: string[] = []
  const check = (model, dollars) => {
    const got = addTaskUsage({}, 't', { model, usage: U }).t.cost
    if (!near(got, dollars)) wrong.push(`${model}: ${got}, not ${dollars}`)
  }
  for (const [dollars, ids] of Object.entries(expected)) for (const id of ids) check(`claude-${id}`, Number(dollars))
  check(ARN, 0)
  expect(wrong).toEqual([])
})

test('only Haiku 5.5 has a long-prompt price', async () => {
  const usage = { cache_read_input_tokens: 150_000, output_tokens: 1000 }
  expect(near(addTaskUsage({}, 't', { model: 'claude-haiku-5-5', usage }).t.cost, 0.01)).toBe(true)
  expect(near(addTaskUsage({}, 't', { model: 'claude-haiku-4-5-20251001', usage }).t.cost, 0.02)).toBe(true)
})

test('every model ID form is tallied under its version', async () => {
  const cases: [string | undefined, string][] = [
    ['claude-opus-5-6', 'opus-5-6'],
    ['claude-opus-4-20250514', 'opus-4'],
    ['claude-opus-4-0', 'opus-4'],
    ['anthropic/claude-opus-4.8', 'opus-4-8'],
    ['claude-opus-5-7', 'opus-5-7'],
    ['haiku-proxy/claude-opus-5-6', 'opus-5-6'], // a route's name in front does not decide
    ['opus', 'opus'],
    [ARN, 'other'],
    ['__proto__', 'other'],
    ['', 'other'],
    [undefined, 'other'],
  ]
  for (const k of Object.keys(PRICES)) {
    const forms = [`claude-${k}`, `claude-${k}-20251001`, `us.anthropic.claude-${k}-20251001-v1:0`, `global.anthropic.claude-${k}`, `claude-${k}@20251101`, `claude-${k}[1m]`]
    for (const id of forms) cases.push([id, k])
  }
  const wrong = cases.flatMap(([id, key]) => {
    const got = Object.keys(addStep(newTally(), { model: id, usage: U }).byModel)
    return got.length === 1 && got[0] === key ? [] : [`${id}: ${got}, not ${key}`]
  })
  expect(wrong).toEqual([])
})

test('a session on any single version equals its own baseline', async () => {
  const main = bugfix.steps.filter((s) => !s.agentId)
  const known = { 'opus-5-6': 0.309947, 'opus-4-8': 0.4533875, 'fable-5-2': 0.567131 }
  const wrong: string[] = []
  for (const v of ['opus-5-6', 'opus-5-5', 'opus-5', 'opus-4-8', 'opus-4-1', 'opus-5-7', 'fable-5-2', 'fable-5-1', 'fable-5']) {
    const s = run(main.map((x) => ({ ...x, model: `claude-${v}` })))
    const b = s.baselines[v.split('-')[0]]
    if (!near(b.low, s.measured.cost) || !near(b.high, s.measured.cost)) wrong.push(`${v}: ${b.low}-${b.high}, measured ${s.measured.cost}`)
    if (known[v] && !near(s.measured.cost, known[v])) wrong.push(`${v}: measured ${s.measured.cost}, not ${known[v]}`)
  }
  expect(wrong).toEqual([])
})

test('a session re-routed from Opus 5.6 to 4.8 half way equals its own baseline', async () => {
  const s = run([
    { model: 'claude-opus-5-6', usage: { input_tokens: 1000, ...write1h(10_000), output_tokens: 1000 } },
    { model: 'claude-opus-4-8', usage: { input_tokens: 1000, cache_read_input_tokens: 10_000, ...write5m(2000), output_tokens: 1000 } },
  ])
  expect(near(s.measured.cost, 0.1515)).toBe(true)
  expect(near(s.baselines.opus.low, 0.1515) && near(s.baselines.opus.high, 0.1515)).toBe(true)
  expect(near(s.baselines.fable.low, 0.278)).toBe(true)
  expect(statusLine(s)?.includes('no delegation yet · all-Fable est. $0.28')).toBe(true)
})

test('an agent is priced at the model the main session ran when it started', async () => {
  const session = (first, second) => run([
    ...(first ? [{ model: first, usage: { ...write1h(10_000), output_tokens: 1000 } }] : []),
    { agentId: 'a', model: 'claude-sonnet-5-6', usage: { ...write5m(4000), output_tokens: 500 } },
    { agentId: 'a', model: 'claude-sonnet-5-6', usage: { cache_read_input_tokens: 4000, ...write5m(1000), output_tokens: 200 } },
    ...(second ? [{ model: second, usage: { cache_read_input_tokens: 10_000, output_tokens: 100 } }] : []),
  ])
  const range = (s) => [s.baselines.opus.low, s.baselines.opus.high].map((x) => x.toFixed(6))
  expect(range(session('claude-opus-4-8', 'claude-opus-4-8'))).toEqual(['0.162000', '0.172850'])
  expect(range(session('claude-opus-5-6', 'claude-opus-4-8'))).toEqual(['0.130300', '0.134640'])
  expect(range(session(undefined, undefined))).toEqual(['0.022800', '0.022800'])
})

test('the panel names each version, and says when a price is borrowed or missing', async () => {
  const ids = ['claude-opus-5-6', 'claude-opus-5-7', 'claude-haiku-4-5-20251001', ARN]
  const lines = panelLines(run(ids.map((model) => ({ model, usage: U })))).map((l) => l.text)
  for (const name of ['  Opus 5.6 ', '  Opus 5.7 ', '  Haiku 4.5 ']) expect(lines.some((l) => l.startsWith(name))).toBe(true)
  expect(lines).toContain('  Opus 5.7: version not in the price list, priced as Opus 5.6.')
  expect(lines).toContain('  other: model not recognised, counted at $0, so savings cannot be stated.')
  expect(lines).toContain("  Versions: the main session's own, or else the current one (Opus 5.6, Fable 5.2).")
  const real = panelLines(replay(planner)).map((l) => l.text).join('\n')
  for (const name of ['Opus 5.5', 'Fable 5.2', 'Haiku 5.5']) expect(real.includes(`  ${name} `)).toBe(true)
  expect(real.includes('priced as')).toBe(false)
})
