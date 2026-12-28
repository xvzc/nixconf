// The agent record (PROTOCOL.md, Agent record) and the identity it is written under.

export type AgentState = 'busy' | 'idle' | 'waiting' | 'ended'

export type TmuxLocation = { socket: string; session: string; window: string; pane: string }

export type AgentRecord = {
  v: 1
  client_type: 'claude-code'
  device: string
  agent_id: string
  session_id: string
  started_at: number
  name: string
  state: AgentState
  cwd: string
  pid: number
  updated_at: number
  data: { title: string | null; tmux?: TmuxLocation }
}

// Who this agent is and where its files are, and whether the main loop runs a
// turn. The identity is set once at the first `session.start`; the messaging
// code (inbox, outbox) reads both from `mesh`.
export type Identity = {
  device: string
  root: string
  agentId: string
  startedAt: number
  pid: number
}

export const mesh: { identity: Identity | undefined; isBusy: boolean } = { identity: undefined, isBusy: false }

export type RecordFields = {
  sessionId: string
  state: AgentState
  cwd: string
  title: string
  tmux: TmuxLocation | undefined
  updatedAt: number
}

function basename(path: string): string {
  const parts = path.split('/').filter(part => part !== '')
  return parts[parts.length - 1] ?? path
}

// `<project>-<last 7 non-dash chars of the session id>`, the same for a resumed
// session: the name of an untitled agent, and the title a bare `/remote-control` gives it.
export function defaultName(cwd: string, sessionId: string): string {
  const suffix = sessionId.replace(/-/g, '').slice(-7)
  return `${basename(cwd)}-${suffix}`
}

// The session's title, else the default name.
export function agentName(title: string, cwd: string, sessionId: string): string {
  return title !== '' ? title : defaultName(cwd, sessionId)
}

// The Remote Control name: `<device>_<agent name>`, as the app lists sessions of
// every device together.
export function remoteName(device: string, name: string): string {
  return `${device}_${name}`
}

// The key order is fixed, so equal content is equal text.
export function buildRecord(identity: Identity, fields: RecordFields): AgentRecord {
  const data: AgentRecord['data'] = { title: fields.title !== '' ? fields.title : null }
  if (fields.tmux !== undefined) data.tmux = fields.tmux
  return {
    v: 1,
    client_type: 'claude-code',
    device: identity.device,
    agent_id: identity.agentId,
    session_id: fields.sessionId,
    started_at: identity.startedAt,
    name: agentName(fields.title, fields.cwd, fields.sessionId),
    state: fields.state,
    cwd: fields.cwd,
    pid: identity.pid,
    updated_at: fields.updatedAt,
    data,
  }
}

export function recordText(record: AgentRecord): string {
  return `${JSON.stringify(record)}\n`
}
