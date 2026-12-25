import { expect, test } from 'claude-code/testing'

const ROOT = '/repo'
const USAGE = { model: 'claude-opus-5-6', input_tokens: 0, output_tokens: 1000 }

function project(on, opts: { report?: string; exitCode?: number } = {}) {
  const runs: { argv: string[]; init?: { stdin?: string } }[] = []
  const toasts: string[] = []
  on('prompt.submit', (_, e) => ({ text: e.text }))
  on('turn.complete', (_, e) => ({ text: e.answer }))
  on('ui.status', () => ({ value: undefined }))
  on('ui.log', () => ({ value: undefined }))
  on('ui.toast', (_, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  on('clock.now', () => ({ value: 1766750400000 }))
  on('fs.exists', () => ({ value: false }))
  on('fs.read', () => {
    throw new Error('ENOENT')
  })
  on('process.run', (_, e) => {
    runs.push(e)
    const route = JSON.stringify({ root: ROOT, card: 'tierwise: route' })
    const report = e.argv.some((a) => a.endsWith('/bin/savings'))
    return { value: { exitCode: report ? opts.exitCode ?? 0 : 0, stdout: report ? opts.report ?? '' : route, stderr: 'bad week' } }
  })
  on('turn.step', async function* (_, e) {
    return { turnId: e.turnId, index: e.index, answer: '', toolUses: [], stopReason: 'end_turn', usage: USAGE }
  })
  const recorded = () => runs.filter((r) => r.argv.includes('--record')).map((r) => JSON.parse(r.init?.stdin ?? '{}'))
  return { runs, toasts, recorded }
}

async function turn($, end = {}) {
  const s = $.turn.step({ turnId: 'turn-1', index: 0, model: 'claude-opus-5-6', messageCount: 1 })
  while (!(await s.next()).done);
  await $.turn.complete({ turnId: 'turn-1', answer: 'ok', durationMs: 5, isAborted: false, reason: 'answer', ...end } as never)
}

const route = ($) => $.prompt.submit({ text: 'Add a CSV exporter', origin: { kind: 'composer' } } as never)

test('each finished turn records the session totals under one id', async ($, on) => {
  const p = project(on)
  await route($)
  await turn($)
  await turn($)
  const [a, b] = p.recorded()
  expect([a.root, a.requests, b.requests, a.comparable]).toEqual([ROOT, 1, 2, true])
  expect(a.id === b.id && /^[\w-]{8,80}$/.test(a.id)).toBe(true)
})

test('nothing is recorded outside a project', async ($, on) => {
  const p = project(on)
  await turn($)
  expect(p.recorded().length).toBe(0)
})

test('/tierwise-savings history shows the report, with only the flags it knows', async ($, on) => {
  const p = project(on, { report: 'By week' })
  const ask = (args: string) => $.command.run({ command: 'tierwise-savings', args, origin: { kind: 'composer' }, presentation: 'prompt' } as never)
  expect((await ask('history --weeks 4'))?.text).toBe('By week')
  expect(p.runs.at(-1)?.argv.slice(2)).toEqual(['--weeks', '4'])
  expect((await ask('history --record'))?.text.startsWith('Usage: /tierwise-savings')).toBe(true)
  expect((await ask('nonsense'))?.text.startsWith('Usage: /tierwise-savings')).toBe(true)
  expect(p.recorded().length).toBe(0)
})

test('a report that fails says why', async ($, on) => {
  project(on, { exitCode: 2 })
  const r = await $.command.run({ command: 'tierwise-savings', args: 'history', origin: { kind: 'composer' }, presentation: 'prompt' } as never)
  expect(r?.text).toBe('Tierwise could not read the savings history: bad week')
})

test('a safety stop is explained at once, and an ordinary end is silent', async ($, on) => {
  const p = project(on)
  await route($)
  await turn($)
  expect(p.toasts).toEqual([])
  await turn($, { reason: 'refusal', refusal: { category: 'general_harms', explanation: null } })
  expect(p.toasts).toEqual([
    "Claude's safeguards stopped this session (category: general harms), not Tierwise. This can happen with safe, normal work and is not a finding about your code.",
  ])
})
