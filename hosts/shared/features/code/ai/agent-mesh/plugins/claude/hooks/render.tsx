import type { EngineInterface, On } from 'claude-code'
import { readJson, resolveRoot } from './files'
import { MAX_NAME_LENGTH, parseAddress, stripControl } from './messaging'

// A compact row for each agent-mesh tool call and result in the transcript. Display
// only: the model reads, and the transcript stores, the full result; the full
// view (ctrl+o, --verbose) and an error keep the engine's own drawing.

const SEND_TOOL = 'mcp__agent-mesh__send'
const AGENTS_TOOL = 'mcp__agent-mesh__agents'
const INBOX_TOOL = 'mcp__agent-mesh__inbox'

const ID_TAIL_LENGTH = 4
const MAX_SEND_TARGETS = 200

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined
}

// A plugin tool's result is the string its `tool.run` hook returned: JSON text.
function parseOutput(output: unknown): Record<string, unknown> | undefined {
  if (typeof output !== 'string') return asRecord(output)
  try {
    return asRecord(JSON.parse(output))
  } catch {
    return undefined
  }
}

function deviceOf(address: unknown): string | undefined {
  if (typeof address !== 'string') return undefined
  const cut = address.indexOf('/')
  return cut > 0 ? address.slice(0, cut) : undefined
}

// `<device>/<agent id>` with the agent id cut to its last characters.
function shortAddress(address: string): string {
  const cut = address.indexOf('/')
  return cut < 0 ? address : `${address.slice(0, cut + 1)}…${address.slice(-ID_TAIL_LENGTH)}`
}

function summarizeAgents(result: Record<string, unknown>): string | undefined {
  if (!Array.isArray(result.agents)) return undefined
  const perDevice = new Map<string, number>()
  for (const agent of result.agents) {
    const device = deviceOf(asRecord(agent)?.address)
    if (device === undefined) return undefined
    perDevice.set(device, (perDevice.get(device) ?? 0) + 1)
  }
  const total = result.agents.length
  const devices = [...perDevice].sort(([a], [b]) => a.localeCompare(b)).map(([device, count]) => `${device} ${count}`)
  return [`${total} ${total === 1 ? 'agent' : 'agents'}`, ...devices].join(' · ')
}

// `<device>/<name>` from the target's record, or the short address when the record has no name.
async function describeTarget($: EngineInterface, to: string): Promise<string> {
  const address = parseAddress(to)
  if (address === undefined) return shortAddress(to)
  const root = resolveRoot((await $.env.get('AGENT_MESH_DIR')) ?? '', (await $.env.get('HOME')) ?? '')
  const record = asRecord(await readJson($, `${root}/agents/${address.device}/${address.agentId}.json`))
  const name = typeof record?.name === 'string' ? stripControl(record.name).slice(0, MAX_NAME_LENGTH) : ''
  return name !== '' ? `${address.device}/${name}` : shortAddress(to)
}

// `target` is the call's described target, absent after a reload of the mod's code.
function summarizeSend(result: Record<string, unknown>, target: string | undefined): string | undefined {
  if (result.outcome === 'pending') return 'pending'
  if (result.outcome === 'undeliverable' && typeof result.reason === 'string') return `undeliverable: ${result.reason}`
  if (result.outcome !== 'delivered') return undefined
  return target === undefined ? 'delivered' : `delivered → ${target}`
}

function summarizeInbox(result: Record<string, unknown>): string | undefined {
  if (!Array.isArray(result.messages) || typeof result.remaining !== 'number') return undefined
  const count = result.messages.length
  return `${count} ${count === 1 ? 'message' : 'messages'} read · ${result.remaining} left`
}

export function registerRender(on: On): void {
  // The send result does not name its target, which only the call's input has.
  const sendTargets = new Map<string, string>()
  on('tool.call', { tool: SEND_TOOL }, async ($, e, next) => {
    if (typeof e.to === 'string') {
      sendTargets.set(e.tool_use_id, await describeTarget($, e.to))
      if (sendTargets.size > MAX_SEND_TARGETS) sendTargets.delete(sendTargets.keys().next().value as string)
    }
    return next(e)
  })

  // The call line would show the whole input, body included.
  on('ui.render', { component: 'ToolUse' }, async ($, e, next) => {
    const { tool, input, isErrored, isInterrupted, isExpanded } = e.props
    if (tool !== SEND_TOOL || isErrored || isInterrupted || isExpanded === true) return next(e)
    const to = asRecord(input)?.to
    if (typeof to !== 'string' || parseAddress(to) === undefined) return next(e)
    const target = sendTargets.get(e.requestId) ?? (await describeTarget($, to))
    const { Text } = $.ui.resolve(e)
    return <Text dimColor>{`send → ${target}`}</Text>
  })

  on('ui.render', { component: 'ToolResult' }, ($, e, next) => {
    const { tool, output, isErrored, isExpanded } = e.props
    if (isErrored || isExpanded === true) return next(e)
    const result = tool === AGENTS_TOOL || tool === SEND_TOOL || tool === INBOX_TOOL ? parseOutput(output) : undefined
    if (result === undefined) return next(e)
    const summary =
      tool === AGENTS_TOOL ? summarizeAgents(result) : tool === INBOX_TOOL ? summarizeInbox(result) : summarizeSend(result, sendTargets.get(e.requestId))
    if (summary === undefined) return next(e)
    const { Text } = $.ui.resolve(e)
    return <Text dimColor>{summary}</Text>
  })
}
