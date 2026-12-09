import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

const ROOT = '/mesh'
const DEVICE = 'test-device'
const PID = 4242
const START = 1_795_711_500_000
const ULID_A = '01JDV1Z4R8C2B7K9M3N5P7Q1S3'
const ULID_B = '01JDV1Y0A2B4C6D8E0F2G4H6J8'
const AGENTS = `${ROOT}/agents/${DEVICE}`
const FALLBACK = `${ROOT}/clients/claude-code/${PID}.json`

type Options = {
  env?: Record<string, string>
  files?: Record<string, string>
  // The identity `$.state` answers with.
  now?: number
  state?: { agent_id: string; started_at: number; pid?: number }
}

// The world beneath the mod: an in-memory file system, `mv` and `rm` on it,
// and every operation in order.
function world(on: On, options: Options = {}) {
  const files = new Map(Object.entries(options.files ?? {}))
  const ops: string[] = []
  const gate: { hold: Promise<void> | undefined } = { hold: undefined }
  const session = { id: 'session-1' }
  mock.env(on, { AGENT_MESH_DEVICE: DEVICE, AGENT_MESH_DIR: ROOT, ...options.env })
  const clock = mock.clock(on, { now: options.now ?? START })

  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.id', () => ({ value: session.id }))
  const commands: string[] = []
  on('command.run', (_, e) => {
    commands.push(`/${e.command} ${e.args}`)
    if (e.command !== 'rename') return { text: '' }
    // What Claude Code 2.1.329 answers: no text, the title in the model's note.
    return {
      context: [`<system-reminder>\nThe user named this session "${e.args}". This may indicate the session's focus or intent.\n</system-reminder>`],
    }
  })
  on('session.end', () => ({ sessionId: session.id }))
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('turn.complete', () => ({ text: '' }))
  on('classic.SessionStart', () => ({}))
  on('classic.UserPromptSubmit', () => ({}))
  on('classic.PermissionRequest', () => ({}))
  on('classic.PostToolUse', () => ({}))
  on('process.hookEnv', () => ({ value: { CLAUDE_PID: String(PID) } }))
  if (options.state !== undefined) on('state.get', () => ({ value: { value: options.state, version: 1 } }))
  on('fs.read', (_, e) => {
    const text = files.get(e.path)
    return text === undefined ? { deny: 'ENOENT' } : { value: text }
  })
  on('fs.write', async (_, e) => {
    if (gate.hold !== undefined) await gate.hold
    ops.push(`write ${e.path}`)
    files.set(e.path, e.text)
    return { value: undefined }
  })
  on('process.run', (_, e) => {
    const [cmd, ...args] = e.argv
    const done = (stdout = '') => ({ value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } })
    if (cmd === 'mv') {
      const [, from = '', to = ''] = args
      ops.push(`mv ${from} ${to}`)
      files.set(to, files.get(from) ?? '')
      files.delete(from)
      return done()
    }
    if (cmd === 'rm') {
      ops.push(`rm ${args[args.length - 1]}`)
      files.delete(args[args.length - 1] ?? '')
      return done()
    }
    if (cmd === 'tmux') return done('main\t3\n')
    throw new Error(`unexpected command ${e.argv.join(' ')}`)
  })

  const records = () =>
    [...files.entries()]
      .filter(([path]) => path.startsWith(`${AGENTS}/`) && !path.includes('/.tmp-'))
      .map(([, text]) => JSON.parse(text) as Record<string, unknown>)
  return { files, ops, gate, session, clock, records, commands }
}

const START_EVENT = { cwd: '/home/me/proj', surface: 'terminal', isInteractive: true } as const

test('the record is written at start with every field the daemon requires', async ($, on) => {
  const w = world(on, { env: { TMUX: '/tmp/tmux-1/default,99,0', TMUX_PANE: '%7' } })
  await $.session.start(START_EVENT)
  await w.clock.settle()

  const [record] = w.records()
  expect(w.records().length).toBe(1)
  const { agent_id: agentId } = record as { agent_id: string }
  expect(agentId).toMatch(/^[0-9A-HJKMNP-TV-Z]{26}$/)
  expect(record).toEqual({
    v: 1,
    client_type: 'claude-code',
    device: DEVICE,
    agent_id: agentId,
    session_id: 'session-1',
    started_at: START,
    name: 'proj-sessio',
    state: 'idle',
    cwd: '/home/me/proj',
    pid: PID,
    updated_at: START,
    data: { title: null, tmux: { socket: '/tmp/tmux-1/default', session: 'main', window: '3', pane: '%7' } },
  })
  expect(w.files.has(`${AGENTS}/${agentId}.json`)).toBe(true)
  expect(JSON.parse(w.files.get(FALLBACK) ?? '{}')).toEqual({ agent_id: agentId, started_at: START })
})

test('no tmux data outside tmux', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()

  expect(w.records()[0]?.data).toEqual({ title: null })
})

test('every write goes to a .tmp- file in the same directory, then mv', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  await $.turn.start({ text: 'hi', turnId: 't1' })
  await w.clock.settle()
  await w.clock.advance(5000)

  const writes = w.ops.filter(op => op.startsWith('write '))
  expect(writes.length).toBeGreaterThan(2)
  for (const op of w.ops.filter(op => op.startsWith('write '))) {
    expect(op).toMatch(/^write (\/mesh\/agents\/test-device|\/mesh\/clients\/claude-code)\/\.tmp-/)
  }
  w.ops.forEach((op, i) => {
    if (!op.startsWith('write ')) return
    const tmp = op.slice(6)
    const dir = tmp.slice(0, tmp.lastIndexOf('/'))
    expect(w.ops[i + 1]).toMatch(new RegExp(`^mv ${tmp.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} ${dir}/[^/]+\\.json$`))
  })
})

test('state follows the turn and the dialogs', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  await $.turn.start({ text: 'hi', turnId: 't1' })
  await w.clock.settle()
  expect(w.records()[0]?.state).toBe('busy')

  await $.classic.PermissionRequest({ tool_name: 'Bash', tool_input: { command: 'ls' } })

  await w.clock.settle()
  expect(w.records()[0]?.state).toBe('waiting')

  await $.classic.PostToolUse({ tool_name: 'Bash', tool_input: { command: 'ls' }, tool_response: '', tool_use_id: 'u' })

  await w.clock.settle()
  expect(w.records()[0]?.state).toBe('busy')
})

test('a prompt with a session title sets the name and data.title', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  await $.classic.UserPromptSubmit({ prompt: 'x', session_title: 'My title' })
  await w.clock.settle()

  expect(w.records()[0]).toMatchObject({ name: 'My title', data: { title: 'My title' } })
})

test('a SessionStart with a session title names the agent before any prompt', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  await $.classic.SessionStart({ source: 'resume', session_title: 'Resumed' })
  await w.clock.settle()

  expect(w.records()[0]).toMatchObject({ name: 'Resumed', data: { title: 'Resumed' } })
})

test('a SessionStart before session.start keeps its title', async ($, on) => {
  const w = world(on)
  await $.classic.SessionStart({ source: 'resume', session_title: 'Early' })
  await $.session.start(START_EVENT)
  await w.clock.settle()

  expect(w.records()[0]).toMatchObject({ name: 'Early' })
})

test('a reload keeps the title of the same session, not of another one', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  await $.classic.UserPromptSubmit({ prompt: 'x', session_title: 'Kept' })
  await w.clock.settle()

  await $.session.start(START_EVENT)
  await w.clock.settle()
  expect(w.records()[0]).toMatchObject({ name: 'Kept' })

  w.session.id = 'session-other'
  await $.session.start(START_EVENT)
  await w.clock.settle()
  expect((w.records()[0]?.data as Record<string, unknown>).title).toBeNull()
})

test('a bare /remote-control renames the session to <project>-<6> and connects as <device>_<that>', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  const typed = { origin: { kind: 'composer' }, presentation: { isFullscreen: false, columns: 80 } } as const

  await $.command.run({ command: 'remote-control', args: '', ...typed })
  await w.clock.settle()
  expect(w.commands).toEqual(['/remote-control test-device_proj-sessio', '/rename proj-sessio'])
  expect(w.records()[0]).toMatchObject({ name: 'proj-sessio' })

  // A title someone gave is replaced too. A name given is kept as typed.
  await $.classic.UserPromptSubmit({ prompt: 'x', session_title: 'Custom' })
  await $.command.run({ command: 'remote-control', args: '', ...typed })
  await w.clock.settle()
  await $.command.run({ command: 'remote-control', args: 'mine', ...typed })
  await w.clock.settle()
  expect(w.commands.slice(2)).toEqual(['/remote-control test-device_proj-sessio', '/rename proj-sessio', '/remote-control mine'])
  expect(w.records()[0]).toMatchObject({ name: 'proj-sessio' })
})

test('/rename names the agent at once', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  const typed = { origin: { kind: 'composer' }, presentation: { isFullscreen: false, columns: 80 } } as const

  await $.command.run({ command: 'rename', args: 'New name', ...typed })
  await w.clock.settle()
  expect(w.records()[0]).toMatchObject({ name: 'New name' })
})

test('no Remote Control command is run by itself', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await $.classic.SessionStart({ source: 'startup' })
  await w.clock.advance(5000)
  expect(w.commands).toEqual([])
})

test('the 5 s refresh writes the same bytes, and updated_at changes only with the content', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  const path = `${AGENTS}/${w.records()[0]?.agent_id}.json`
  const first = w.files.get(path)
  const writes = () => w.ops.filter(op => op.startsWith(`mv `) && op.endsWith(path)).length

  await w.clock.advance(5000)
  await w.clock.advance(5000)
  expect(writes()).toBe(3)
  expect(w.files.get(path)).toBe(first)

  await $.turn.start({ text: 'hi', turnId: 't1' })

  await w.clock.settle()
  expect(w.records()[0]?.updated_at).toBe(START + 10_000)
  const busy = w.files.get(path)
  await w.clock.advance(5000)
  expect(w.files.get(path)).toBe(busy)
})

test('/clear keeps the agent, changes the session and clears the title', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  await $.classic.UserPromptSubmit({ prompt: 'x', session_title: 'My title' })
  await w.clock.settle()
  const before = w.records()[0] as Record<string, unknown>

  await $.session.end({ reason: 'clear', sessionId: 'session-1', resume: { id: 'session-1' } })

  await w.clock.settle()
  w.session.id = 'session-2'
  await w.clock.advance(300)

  expect(w.records().length).toBe(1)
  expect(w.records()[0]).toMatchObject({
    agent_id: before.agent_id,
    session_id: 'session-2',
    state: 'idle',
    data: { title: null },
  })
  expect(w.records().every(r => r.state !== 'ended')).toBe(true)
})

test('/resume keeps the agent and changes the session; no ended record', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  const before = w.records()[0] as Record<string, unknown>

  await $.session.end({ reason: 'resume', sessionId: 'session-1', resume: { id: 'session-1' } })

  await w.clock.settle()
  w.session.id = 'session-9'
  await w.clock.advance(300)

  expect(w.records()[0]).toMatchObject({ agent_id: before.agent_id, session_id: 'session-9' })
  expect(w.files.has(FALLBACK)).toBe(true)
})

test('ended is the last write, even with a refresh in flight, and the fallback file goes', async ($, on) => {
  const w = world(on)
  await $.session.start(START_EVENT)
  await w.clock.settle()
  const path = `${AGENTS}/${w.records()[0]?.agent_id}.json`

  // The refresh starts and stalls inside its write.
  let release: () => void = () => undefined
  w.gate.hold = new Promise<void>(resolve => (release = resolve))
  await w.clock.advance(5000)
  const stalled = w.ops.length
  const ending = $.session.end({ reason: 'prompt_input_exit', sessionId: 'session-1', resume: { id: 'session-1' } })
  await w.clock.settle()
  release()
  w.gate.hold = undefined
  await ending

  const moves = w.ops.filter(op => op.startsWith('mv ') && op.endsWith(` ${path}`))
  expect(w.ops.length).toBeGreaterThan(stalled)
  expect(JSON.parse(w.files.get(path) ?? '{}').state).toBe('ended')
  // Nothing renames onto the record after `ended`.
  const lastMove = w.ops.map((op, i) => [op, i] as const).filter(([op]) => op.startsWith('mv ') && op.endsWith(` ${path}`)).pop()
  expect(lastMove).toBeDefined()
  expect(w.ops.slice((lastMove?.[1] ?? 0) + 1).filter(op => op.startsWith('mv ')).length).toBe(0)
  expect(moves.length).toBeGreaterThanOrEqual(2)
  expect(w.ops[w.ops.length - 1]).toBe(`rm ${FALLBACK}`)
  expect(w.files.has(FALLBACK)).toBe(false)

  // The refresh is stopped.
  const count = w.ops.length
  await w.clock.advance(15_000)
  expect(w.ops.length).toBe(count)
})

test('the agent id comes from $.state first', async ($, on) => {
  const w = world(on, {
    state: { agent_id: ULID_A, started_at: START - 1000, pid: PID },
    files: {
      [FALLBACK]: JSON.stringify({ agent_id: ULID_B, started_at: START - 5 }),
      [`${AGENTS}/${ULID_B}.json`]: JSON.stringify({ pid: PID, state: 'idle' }),
    },
  })
  await $.session.start(START_EVENT)
  await w.clock.settle()

  expect(w.records().find(r => r.agent_id === ULID_A)).toMatchObject({ started_at: START - 1000 })
})

test('$.state kept by another process is not reused', async ($, on) => {
  const w = world(on, { state: { agent_id: ULID_A, started_at: START - 1000, pid: PID + 1 } })
  await $.session.start(START_EVENT)
  await w.clock.settle()

  expect(w.records().some(r => r.agent_id === ULID_A)).toBe(false)
  expect(w.records()[0]).toMatchObject({ started_at: START })
})

test('the fallback file is reused while its record is this process\'s and not ended', async ($, on) => {
  const w = world(on, {
    files: {
      [FALLBACK]: JSON.stringify({ agent_id: ULID_B, started_at: START - 5000 }),
      [`${AGENTS}/${ULID_B}.json`]: JSON.stringify({ pid: PID, state: 'busy' }),
    },
  })
  await $.session.start(START_EVENT)
  await w.clock.settle()

  expect(w.records().find(r => r.agent_id === ULID_B)).toMatchObject({ started_at: START - 5000, state: 'idle' })
})

for (const [name, record] of [
  ['the record is another process\'s', { pid: PID + 1, state: 'idle' }],
  ['the record ended', { pid: PID, state: 'ended' }],
  ['there is no record', undefined],
] as const) {
  test(`the fallback file is not reused when ${name}`, async ($, on) => {
    const files: Record<string, string> = { [FALLBACK]: JSON.stringify({ agent_id: ULID_B, started_at: START - 5000 }) }
    if (record !== undefined) files[`${AGENTS}/${ULID_B}.json`] = JSON.stringify(record)
    const w = world(on, { files })
    await $.session.start(START_EVENT)
    await w.clock.settle()

    const mine = w.records().filter(r => r.pid === PID && r.state !== 'ended')
    expect(mine.length).toBe(1)
    expect(mine[0]?.agent_id).not.toBe(ULID_B)
    expect(mine[0]?.started_at).toBe(START)
    expect(JSON.parse(w.files.get(FALLBACK) ?? '{}').agent_id).toBe(mine[0]?.agent_id)
  })
}

test('an invalid device name makes the mod do nothing', async ($, on) => {
  const w = world(on, { env: { AGENT_MESH_DEVICE: 'Bad_Name' } })
  await $.session.start(START_EVENT)
  await w.clock.settle()
  await $.turn.start({ text: 'hi', turnId: 't1' })
  await w.clock.settle()
  await w.clock.advance(10_000)

  expect(w.ops).toEqual([])
})

test('a session that is not interactive writes nothing', async ($, on) => {
  const w = world(on)
  await $.session.start({ ...START_EVENT, isInteractive: false })
  await w.clock.settle()

  expect(w.ops).toEqual([])
})

test('AGENT_MESH_DIR empty is $HOME/.cache/agent-mesh', async ($, on) => {
  const w = world(on, { env: { AGENT_MESH_DIR: '', HOME: '/home/me' } })
  await $.session.start(START_EVENT)
  await w.clock.settle()

  expect([...w.files.keys()].filter(path => path.startsWith(`/home/me/.cache/agent-mesh/agents/${DEVICE}/`)).length).toBe(1)
})

for (const [configured, root] of [
  ['~/mesh', '/home/me/mesh'],
  ['~', '/home/me'],
  ['/abs/mesh', '/abs/mesh'],
  ['~other/mesh', '~other/mesh'],
] as const) {
  test(`AGENT_MESH_DIR ${configured} is ${root}`, async ($, on) => {
    const w = world(on, { env: { AGENT_MESH_DIR: configured, HOME: '/home/me' } })
    await $.session.start(START_EVENT)
    await w.clock.settle()

    expect([...w.files.keys()].some(path => path.startsWith(`${root}/agents/${DEVICE}/`))).toBe(true)
  })
}

test('a fractional clock gives whole-number timestamps', async ($, on) => {
  const w = world(on, { now: START + 0.75 })
  await $.session.start(START_EVENT)
  await w.clock.settle()

  const [record] = w.records()
  expect(record?.started_at).toBe(START)
  expect(record?.updated_at).toBe(START)
})
