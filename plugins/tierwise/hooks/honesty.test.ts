import { expect, test } from 'claude-code/testing'
import { addStep, historyEntry, nameAgent, newTally, panelLines, statusLine, summarize } from './savings.js'

// A real small task (evals/tasks/pricing-stale), 25 Dec 2026, Claude Code 2.1.358, every request on Opus 5.6.
// Claude Code reported $0.5816 with Tierwise and $0.2047 for the same task on plain Opus. Both passed 5 of 5 hidden tests.
// [agent, [input, cache read, 5-minute write, 1-hour write, output]], in the order they were sent
const STEPS: [string | null, number[]][] = [
  [null, [2, 10994, 0, 14790, 310]],
  [null, [2, 25784, 0, 7442, 1308]],
  [null, [2, 33226, 0, 5554, 373]],
  [null, [2, 38780, 0, 1049, 565]],
  ["tierwise:reviewer", [2, 6085, 1135, 0, 183]],
  ["tierwise:security-reviewer", [2, 4534, 2261, 0, 222]],
  ["tierwise:security-reviewer", [2, 6795, 5245, 0, 1225]],
  ["tierwise:reviewer", [2, 7220, 3795, 0, 1295]],
  ["tierwise:reviewer", [2, 11015, 2158, 0, 662]],
  ["tierwise:security-reviewer", [2, 12040, 1915, 0, 981]],
  ["tierwise:reviewer", [2, 13173, 787, 0, 417]],
  ["tierwise:security-reviewer", [2, 13955, 1297, 0, 410]],
  [null, [2, 39829, 0, 2658, 246]],
  [null, [2, 42487, 0, 822, 645]],
]
const WITH_TIERWISE = 0.5816
const PLAIN_OPUS = 0.2047

function tally(steps = STEPS) {
  let t = newTally()
  for (const [agent, [input, read, w5, w1, output]] of steps) {
    if (agent) t = nameAgent(t, agent, agent)
    const usage = { input_tokens: input, cache_read_input_tokens: read, ephemeral_5m_input_tokens: w5, ephemeral_1h_input_tokens: w1, cache_creation_input_tokens: w5 + w1, output_tokens: output }
    t = addStep(t, { agentId: agent ?? undefined, model: 'claude-opus-5-6', usage })
  }
  return t
}

test('the measured cost is what Claude Code itself reported', async () => {
  expect(Math.abs(summarize(tally()).measured.cost - WITH_TIERWISE) < 0.0005).toBe(true)
})

test('reviews are not counted as work a plain session would have done', async () => {
  const s = summarize(tally())
  const main = summarize(tally(STEPS.filter(([agent]) => !agent)))
  expect(Math.abs(s.baselines.opus.low - main.measured.cost) < 1e-9).toBe(true)
  expect(s.baselines.opus.low >= PLAIN_OPUS).toBe(true) // still not lower than what plain Opus really cost
  expect(s.baselines.opus.high > WITH_TIERWISE).toBe(true) // the high end: reviews included, one growing session
})

test('a small task that cost more is never reported as a saving', async () => {
  const line = statusLine(summarize(tally()))
  expect(line?.includes('all-Opus est. $0.37–$0.68, from 59% more to 14% less')).toBe(true)
  expect(/all-Opus[^·]*saves/.test(line ?? '')).toBe(false)
  const text = panelLines(summarize(tally())).map((l) => l.text).join('\n')
  expect(text.includes('Low end: without Tierwise\'s reviews')).toBe(true)
  expect(text.includes('On small tasks a plain session costs less than that')).toBe(true)
})

test('other agents still count as work one model would have done', async () => {
  const built = STEPS.map(([agent, n]) => [agent && 'tierwise:builder', n] as [string | null, number[]])
  const s = summarize(tally(built))
  const main = summarize(tally(STEPS.filter(([agent]) => !agent)))
  expect(s.baselines.opus.low > main.measured.cost).toBe(true)
})

test('the history entry carries the session totals and both ranges', async () => {
  const s = summarize(tally())
  expect(historyEntry(s)).toEqual({
    cost: s.measured.cost, tokens: s.measured.tokens, requests: STEPS.length, comparable: true,
    opus: [s.baselines.opus.low, s.baselines.opus.high], fable: [s.baselines.fable.low, s.baselines.fable.high],
  })
  const unknown = summarize(addStep(tally(), { model: 'mystery', usage: { output_tokens: 5 } }))
  expect(historyEntry(unknown).comparable).toBe(false)
})

test('the principal is a reviewer too: its review is not in the low end', async () => {
  const principal = STEPS.map(([agent, n]) => [agent && 'tierwise:principal', n] as [string | null, number[]])
  const main = summarize(tally(STEPS.filter(([agent]) => !agent)))
  expect(Math.abs(summarize(tally(principal)).baselines.opus.low - main.measured.cost) < 1e-9).toBe(true)
})
