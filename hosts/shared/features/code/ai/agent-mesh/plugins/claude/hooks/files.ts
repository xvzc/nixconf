import type { EngineInterface } from 'claude-code'
import { isUlid, makeUlid } from './ulid'

// Paths and writes under $AGENT_MESH_DIR (see PROTOCOL.md, Local files).

const DEVICE_PATTERN = /^[a-z0-9-]+$/

export function isDeviceName(value: string): boolean {
  return DEVICE_PATTERN.test(value)
}

// Resolves config.json path: AGENT_MESH_CONFIG, else $XDG_CONFIG_HOME/agent-mesh/config.json,
// else $HOME/.config/agent-mesh/config.json.
export function resolveConfigPath(explicit: string, xdgConfigHome: string, home: string): string {
  const e = explicit.trim()
  if (e !== '') return e === '~' || e.startsWith('~/') ? `${home}${e.slice(1)}` : e
  const xdg = xdgConfigHome.trim()
  if (xdg !== '') {
    const base = xdg === '~' || xdg.startsWith('~/') ? `${home}${xdg.slice(1)}` : xdg
    return `${base}/agent-mesh/config.json`
  }
  return `${home}/.config/agent-mesh/config.json`
}

// Loads { device, root } from config.json, falling back to AGENT_MESH_DEVICE / AGENT_MESH_DIR
// when no config file is present.
export async function loadClientConfig($: EngineInterface): Promise<{ device: string; root: string }> {
  const home = (await $.env.get('HOME')) ?? ''
  const cfgPath = resolveConfigPath(
    (await $.env.get('AGENT_MESH_CONFIG')) ?? '',
    (await $.env.get('XDG_CONFIG_HOME')) ?? '',
    home,
  )
  const raw = await readJson($, cfgPath)
  if (raw !== null && typeof raw === 'object' && !Array.isArray(raw)) {
    const obj = raw as Record<string, unknown>
    const device = typeof obj.device === 'string' ? obj.device : ''
    const dir = typeof obj.dir === 'string' ? obj.dir : ''
    return { device, root: resolveRoot(dir, home) }
  }
  const device = (await $.env.get('AGENT_MESH_DEVICE')) ?? ''
  const root = resolveRoot((await $.env.get('AGENT_MESH_DIR')) ?? '', home)
  return { device, root }
}

// $AGENT_MESH_DIR as the daemon resolves it: empty or unset is
// $HOME/.cache/agent-mesh, and a leading `~` or `~/` is $HOME.
export function resolveRoot(configured: string, home: string): string {
  if (configured === '') return `${home}/.cache/agent-mesh`
  if (configured === '~' || configured.startsWith('~/')) return `${home}${configured.slice(1)}`
  return configured
}

export function recordPath(root: string, device: string, agentId: string): string {
  return `${root}/agents/${device}/${agentId}.json`
}

// Keyed by the client's process ID: the way an agent finds its ID again if
// $.state did not survive.
export function fallbackPath(root: string, clientPid: number): string {
  return `${root}/clients/claude-code/${clientPid}.json`
}

// One write at a time, in order: the 5 s refresh can never overwrite `ended`.
// A failed task is logged and does not stop the ones after it.
let chain: Promise<void> = Promise.resolve()

export function enqueue($: EngineInterface, task: () => Promise<void>): Promise<void> {
  chain = chain.then(task).catch((error: unknown) => {
    $.ui.log(`agent-mesh: ${String(error).slice(0, 200)}`, { to: 'debug' })
  })
  return chain
}

// Resolves when everything enqueued so far has run.
export function settled(): Promise<void> {
  return chain
}

// Writes to a `.tmp-` name in the same directory, then renames it into place,
// so a reader never sees half a file. The file API has no rename, hence `mv`.
export async function writeAtomic($: EngineInterface, path: string, text: string): Promise<void> {
  const slash = path.lastIndexOf('/')
  const tmp = `${path.slice(0, slash)}/.tmp-${crypto.randomUUID()}`
  await $.fs.write(tmp, text)
  const moved = await $.process.run(['mv', '-f', tmp, path])
  if (moved.exitCode !== 0) {
    await $.process.run(['rm', '-f', tmp])
    throw new Error(`mv failed (${moved.exitCode}): ${moved.stderr.slice(0, 100)}`)
  }
}

// Reads a JSON file, or undefined when it is missing or does not parse.
export async function readJson($: EngineInterface, path: string): Promise<unknown> {
  try {
    return JSON.parse((await $.fs.read(path)) as string)
  } catch {
    return undefined
  }
}

export type AgentIdentity = { agentId: string; startedAt: number }

const STATE_REF = { plugin: 'agent-mesh', key: 'identity' } as const

function asIdentity(value: unknown): AgentIdentity | undefined {
  if (value === null || typeof value !== 'object') return undefined
  const { agent_id: agentId, started_at: startedAt } = value as Record<string, unknown>
  return isUlid(agentId) && typeof startedAt === 'number' ? { agentId, startedAt } : undefined
}

// The agent's ID and start: from $.state if it kept them for this process; else from the file
// named by the process ID, if the record it points to is still this process's
// and not ended; else new. Keeps them in $.state and in that file.
export async function resolveIdentity(
  $: EngineInterface,
  root: string,
  device: string,
  clientPid: number,
  now: number,
): Promise<AgentIdentity> {
  // $.state counts only for this process: a new process (`claude --resume`) is a
  // new agent, and its start must not be an older process's.
  const kept = (await $.state.get(STATE_REF)).value
  let identity = kept?.pid === clientPid ? asIdentity(kept) : undefined
  if (identity === undefined) {
    const saved = asIdentity(await readJson($, fallbackPath(root, clientPid)))
    if (saved !== undefined) {
      const record = await readJson($, recordPath(root, device, saved.agentId))
      const { pid, state } = (record ?? {}) as Record<string, unknown>
      if (pid === clientPid && state !== 'ended') identity = saved
    }
  }
  identity ??= { agentId: makeUlid(now), startedAt: now }
  await $.state.set(STATE_REF, { agent_id: identity.agentId, started_at: identity.startedAt, pid: clientPid })
  return identity
}

export async function saveFallback(
  $: EngineInterface,
  root: string,
  clientPid: number,
  identity: AgentIdentity,
): Promise<void> {
  const body = JSON.stringify({ agent_id: identity.agentId, started_at: identity.startedAt })
  await writeAtomic($, fallbackPath(root, clientPid), `${body}\n`)
}

export async function removeFallback($: EngineInterface, root: string, clientPid: number): Promise<void> {
  await $.process.run(['rm', '-f', fallbackPath(root, clientPid)])
}
