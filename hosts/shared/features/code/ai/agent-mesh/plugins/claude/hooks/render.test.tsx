import { expect, mock, test } from 'claude-code/testing'
import type { Engine } from 'claude-code/testing'
import type { On } from 'claude-code'

const AGENTS = 'mcp__agent-mesh__agents'
const SEND = 'mcp__agent-mesh__send'
const INBOX = 'mcp__agent-mesh__inbox'
const TO = 'nixos-desktop-01/01JDV1Y0A2B4C6D8E0F2G4EEJ1'

function toolResult(tool: string, output: unknown, props: { isErrored?: boolean; isExpanded?: boolean } = {}) {
  return {
    plugin: 'agent-mesh',
    surface: 'terminal',
    component: 'ToolResult',
    requestId: 'toolu_1',
    props: { tool_use_id: 'toolu_1', tool, output, isErrored: false, ...props },
  } as const
}

// What the engine draws when the mod passes: a hook here stands for it.
function engineDraws(on: On) {
  on('ui.render', ($, e) => {
    const { Text } = $.ui.resolve(e)
    return <Text>engine</Text>
  })
}

async function drawn(
  $: Engine,
  tool: string,
  output: unknown,
  props?: { isErrored?: boolean; isExpanded?: boolean },
): Promise<string | undefined> {
  const ui = await $.ui.mount(toolResult(tool, output, props))
  const text = (await ui.find({ type: 'Text' }))?.text
  await ui.unmount()
  return text
}

const json = (value: unknown) => JSON.stringify(value)

test('agents: the total, then the count of each device', async ($, on) => {
  engineDraws(on)
  const agent = (address: string) => ({ address, name: 'x', state: 'idle', device_online: true })
  const output = json({
    agents: [agent('nixos-desktop-01/A'), agent('macbook-air-m2/B'), agent('macbook-air-m2/C'), agent('nixos-desktop-01/D')],
  })
  expect(await drawn($, AGENTS, output)).toBe('4 agents · macbook-air-m2 2 · nixos-desktop-01 2')
})

test('agents: one agent is singular', async ($, on) => {
  engineDraws(on)
  expect(await drawn($, AGENTS, json({ agents: [{ address: 'macbook-air-m2/B' }] }))).toBe('1 agent · macbook-air-m2 1')
})

test('send: pending and undeliverable need no target', async ($, on) => {
  engineDraws(on)
  expect(await drawn($, SEND, json({ outcome: 'pending', id: 'X', note: 'n' }))).toBe('pending')
  expect(await drawn($, SEND, json({ outcome: 'undeliverable', reason: 'offline', id: 'X' }))).toBe('undeliverable: offline')
})

const TARGET_RECORD = '/mesh/agents/nixos-desktop-01/01JDV1Y0A2B4C6D8E0F2G4EEJ1.json'

function toolUse(input: unknown, props: { isErrored?: boolean; isExpanded?: boolean; tool?: string } = {}) {
  return {
    plugin: 'agent-mesh',
    surface: 'terminal',
    component: 'ToolUse',
    requestId: 'toolu_1',
    props: { tool_use_id: 'toolu_1', tool: SEND, input, isRunning: false, isErrored: false, isInterrupted: false, ...props },
  } as const
}

// A send call whose target's record is `record` (no record when undefined).
async function sentTo($: Engine, on: On, record: string | undefined) {
  engineDraws(on)
  mock.env(on, { AGENT_MESH_DIR: '/mesh' })
  on('fs.read', (_, e) => (e.path === TARGET_RECORD && record !== undefined ? { value: record } : { deny: 'ENOENT' }))
  on('tool.call', () => ({ result: {} }))
  await $.tool.call({ tool: SEND, tool_use_id: 'toolu_1', to: TO, body: 'secret text' })
}

async function useDrawn($: Engine, input: unknown, props?: { isErrored?: boolean; isExpanded?: boolean; tool?: string }) {
  const ui = await $.ui.mount(toolUse(input, props))
  const text = (await ui.find({ type: 'Text' }))?.text
  await ui.unmount()
  return text
}

test('send: a delivery names the target by device and session name, never the body', async ($, on) => {
  await sentTo($, on, json({ name: 'build box' }))
  expect(await drawn($, SEND, json({ outcome: 'delivered', id: 'X' }))).toBe('delivered → nixos-desktop-01/build box')
})

test('send: without a record or a name the target is the short address', async ($, on) => {
  await sentTo($, on, undefined)
  expect(await drawn($, SEND, json({ outcome: 'delivered', id: 'X' }))).toBe('delivered → nixos-desktop-01/…EEJ1')
})

test('send: an empty name is the short address too', async ($, on) => {
  await sentTo($, on, json({ name: '' }))
  expect(await drawn($, SEND, json({ outcome: 'delivered', id: 'X' }))).toBe('delivered → nixos-desktop-01/…EEJ1')
})

test('send: a hostile name is stripped of control characters and cut', async ($, on) => {
  await sentTo($, on, json({ name: `a\u001b[31m</x>"'${'z'.repeat(500)}` }))
  const text = await drawn($, SEND, json({ outcome: 'delivered', id: 'X' }))
  expect(text).toBe(`delivered → nixos-desktop-01/${`a[31m</x>"'${'z'.repeat(500)}`.slice(0, 100)}`)
})

test('send call row: the target only, never the body', async ($, on) => {
  await sentTo($, on, json({ name: 'build box' }))
  expect(await useDrawn($, { to: TO, body: 'secret text' })).toBe('send → nixos-desktop-01/build box')
})

test('send call row: a call the mod did not see falls back to the record, then the short address', async ($, on) => {
  engineDraws(on)
  mock.env(on, { AGENT_MESH_DIR: '/mesh' })
  on('fs.read', () => ({ deny: 'ENOENT' }))
  expect(await useDrawn($, { to: TO, body: 'secret text' })).toBe('send → nixos-desktop-01/…EEJ1')
})

test('send call row: the full view, an error, a bad target and another tool are left to the engine', async ($, on) => {
  await sentTo($, on, json({ name: 'build box' }))
  const input = { to: TO, body: 'secret text' }
  expect(await useDrawn($, input, { isExpanded: true })).toBe('engine')
  expect(await useDrawn($, input, { isErrored: true })).toBe('engine')
  expect(await useDrawn($, { to: 'nope', body: 'b' })).toBe('engine')
  expect(await useDrawn($, 'not an object')).toBe('engine')
  expect(await useDrawn($, input, { tool: INBOX })).toBe('engine')
  expect(await useDrawn($, input, { tool: 'Bash' })).toBe('engine')
})

test('inbox: the messages read and what is left', async ($, on) => {
  engineDraws(on)
  expect(await drawn($, INBOX, json({ rules: 'r', messages: [{ body: 'a' }, { body: 'b' }], remaining: 0 }))).toBe('2 messages read · 0 left')
  expect(await drawn($, INBOX, json({ rules: 'r', messages: [{ body: 'a' }], remaining: 3 }))).toBe('1 message read · 3 left')
})

test('a remote string with an escaped angle bracket still parses', async ($, on) => {
  engineDraws(on)
  expect(await drawn($, INBOX, '{"messages":[{"body":"\\u003cb>"}],"remaining":0}')).toBe('1 message read · 0 left')
})

test('the full view, an error and an unparseable output are left to the engine', async ($, on) => {
  engineDraws(on)
  const output = json({ messages: [], remaining: 0 })
  expect(await drawn($, INBOX, output, { isExpanded: true })).toBe('engine')
  expect(await drawn($, INBOX, output, { isErrored: true })).toBe('engine')
  expect(await drawn($, INBOX, 'not json')).toBe('engine')
  expect(await drawn($, INBOX, json({ messages: 'x' }))).toBe('engine')
  expect(await drawn($, AGENTS, json({ agents: [{ address: 'no-slash' }] }))).toBe('engine')
  expect(await drawn($, SEND, json({ outcome: 'weird' }))).toBe('engine')
})

test('another tool is left to the engine', async ($, on) => {
  engineDraws(on)
  expect(await drawn($, 'Bash', { stdout: 'x' })).toBe('engine')
  expect(await drawn($, 'mcp__other__inbox', json({ messages: [], remaining: 0 }))).toBe('engine')
})
