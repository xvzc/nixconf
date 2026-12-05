import type { EngineInterface, Register } from 'claude-code'
import {
  enqueue,
  isDeviceName,
  recordPath,
  resolveRoot,
  removeFallback,
  resolveIdentity,
  saveFallback,
  settled,
  writeAtomic,
} from './files'
import { followUpUnread, registerMessaging, startMessaging, stopMessaging } from './messaging'
import { registerRender } from './render'
import { type AgentState, type TmuxLocation, buildRecord, defaultName, mesh, recordText, remoteName } from './record'

// Writes this agent's record for the agent-mesh daemon, which shares it with
// the other devices (PROTOCOL.md):
//   $AGENT_MESH_DIR/agents/$AGENT_MESH_DEVICE/<agent id>.json
//
// state: busy while the main loop runs a turn, idle between turns, waiting
// while a permission dialog or an MCP input request is open, ended when the
// process ends (never on /clear or /resume, which only change the session).
//
// The mod only writes files; it never talks to the broker, and nothing it does
// waits on the daemon.

const REFRESH_MS = 5000
// The session's title, kept with the session it belongs to: a reload of the mod
// starts the module over with no SessionStart, and the title must stay.
const TITLE_REF = { plugin: 'agent-mesh', key: 'title' } as const

let cwd = ''
let sid = ''
let title = ''
let tmux: TmuxLocation | undefined
let lastKey = ''
// The text of the latest record: what the refresh writes again.
let lastText = ''
let isEnded = false
let isClearing = false
let refresh: { cancel: () => void } | undefined
// Open dialogs: "<loop>|<kind>|<id>", the loop being the agent id or "main".
const pending = new Set<string>()

function stable(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stable).join(',')}]`
  if (value !== null && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b))
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${stable(v)}`).join(',')}}`
  }
  return JSON.stringify(value) ?? 'null'
}

function loopOf(agentId: string | undefined): string {
  return agentId ?? 'main'
}

function dropLoop(loop: string): boolean {
  let isChanged = false
  for (const key of [...pending]) {
    if (key.startsWith(`${loop}|`)) {
      pending.delete(key)
      isChanged = true
    }
  }
  return isChanged
}

// Where this agent runs in tmux, for jumping to it; undefined outside tmux.
async function findTmux($: EngineInterface): Promise<TmuxLocation | undefined> {
  const socket = ((await $.env.get('TMUX')) ?? '').split(',')[0] ?? ''
  const pane = (await $.env.get('TMUX_PANE')) ?? ''
  if (socket === '' || pane === '') return undefined
  try {
    const shown = await $.process.run(['tmux', 'display-message', '-p', '-t', pane, '#{session_name}\t#{window_index}'])
    const cut = shown.stdout.trimEnd().lastIndexOf('\t')
    if (shown.exitCode !== 0 || cut < 0) return undefined
    const text = shown.stdout.trimEnd()
    return { socket, session: text.slice(0, cut), window: text.slice(cut + 1), pane }
  } catch {
    return undefined
  }
}

// Sets the title from a hook's `session_title`; an empty one changes nothing.
async function takeTitle($: EngineInterface, text: string | undefined): Promise<void> {
  if (text === undefined || text === '') return
  title = text
  await $.state.set(TITLE_REF, { session: await $.session.id(), text })
  await emit($)
}

// Writes the current state when it changed. A new session id (after /clear or
// /resume) keeps the agent and changes only the record's session.
async function emit($: EngineInterface): Promise<void> {
  const identity = mesh.identity
  if (identity === undefined || isEnded) return
  const id = await $.session.id()
  const now = Math.floor(await $.clock.now())
  if (sid !== '' && id !== sid) {
    if (isClearing) title = ''
    isClearing = false
    pending.clear()
    lastKey = ''
  }
  sid = id
  const current: AgentState = pending.size > 0 ? 'waiting' : mesh.isBusy ? 'busy' : 'idle'
  const key = `${id}|${current}|${title}|${cwd}`
  if (key === lastKey) return
  lastKey = key
  lastText = recordText(buildRecord(identity, { sessionId: id, state: current, cwd, title, tmux, updatedAt: now }))
  const text = lastText
  void enqueue($, async () => {
    // An emit that was in flight when the process ended must not follow `ended`.
    if (isEnded) return
    await writeAtomic($, recordPath(identity.root, identity.device, identity.agentId), text)
  })
}

export const register: Register = on => {
  registerMessaging(on)
  registerRender(on)

  on('session.start', async ($, e, next) => {
    const result = await next(e)
    if (!e.isInteractive) return result
    const device = (await $.env.get('AGENT_MESH_DEVICE')) ?? ''
    if (!isDeviceName(device)) return result
    const root = resolveRoot((await $.env.get('AGENT_MESH_DIR')) ?? '', (await $.env.get('HOME')) ?? '')
    const pid = Number((await $.process.hookEnv()).CLAUDE_PID)
    if (!Number.isInteger(pid) || pid < 1) return result

    const now = Math.floor(await $.clock.now())
    const { agentId, startedAt } = await resolveIdentity($, root, device, pid, now)
    mesh.identity = { device, root, agentId, startedAt, pid }
    void enqueue($, () => saveFallback($, root, pid, { agentId, startedAt }))

    tmux = await findTmux($)
    cwd = result.cwd
    sid = ''
    // Kept by a reload, or by a SessionStart that came before this hook.
    const kept = (await $.state.get(TITLE_REF)).value
    title = kept !== undefined && kept.session === (await $.session.id()) ? kept.text : ''
    mesh.isBusy = false
    lastKey = ''
    lastText = ''
    isEnded = false
    isClearing = false
    pending.clear()
    refresh?.cancel()
    refresh = $.clock.every(REFRESH_MS, () => {
      const identity = mesh.identity
      if (identity === undefined) return
      // Reads `lastText` when it runs, so it never writes an older record over a newer one.
      void enqueue($, async () => {
        if (isEnded || lastText === '') return
        await writeAtomic($, recordPath(identity.root, identity.device, identity.agentId), lastText)
      })
    })
    await emit($)
    await startMessaging($)
    return result
  })

  // Remote Control is connected only when the person asks (`remoteControlAtStartup`
  // is off). `/remote-control` (or `/rc`) with no name renames the session to the
  // default name, over any title it had, and connects as `<device>_<that name>`,
  // so the app, `--resume` and the mesh agree. Connected already, the command
  // shows its dialog and ignores the name; the rename still happens.
  on('command.run', { command: 'remote-control' }, async ($, e, next) => {
    const identity = mesh.identity
    if (e.args.trim() !== '' || identity === undefined || isEnded) return next(e)
    const id = await $.session.id()
    const name = defaultName(cwd, id)
    const result = await next({ ...e, args: remoteName(identity.device, name) })
    if (title !== name) {
      // From a timer: a command cannot be run from inside a hook on one. The
      // mod's own rename hook does not hear a command the mod ran, so the title
      // is taken here.
      $.clock.after(0, () => {
        void (async () => {
          await $.command.run({ command: 'rename', args: name })
          await takeTitle($, name)
        })().catch((error: unknown) => {
          $.ui.log(`agent-mesh: rename: ${String(error).slice(0, 200)}`, { to: 'debug' })
        })
      })
    }
    return result
  })

  // /rename tells no hook the new title; the note it leaves the model does
  // (`The user named this session "<title>".`), also for a title it generated.
  on('command.run', { command: 'rename' }, async ($, e, next) => {
    const result = await next(e)
    const note = (result.context ?? []).join('\n')
    const renamed = /The user named this session "(.*)"\. /s.exec(note)?.[1]?.trim()
    if (mesh.identity !== undefined && !isEnded) await takeTitle($, renamed)
    return result
  })

  // A resumed or restarted session has its title before any prompt.
  on('classic.SessionStart', async ($, e, next) => {
    const result = await next(e)
    await takeTitle($, e.session_title)
    return result
  })

  on('classic.UserPromptSubmit', async ($, e, next) => {
    if (e.agent_id === undefined) await takeTitle($, e.session_title)
    return next(e)
  })

  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) {
      mesh.isBusy = true
      await emit($)
    }
    return next(e)
  })

  // The loop's next model request means its dialogs were answered.
  on('turn.step', async function* ($, e, next) {
    if (dropLoop(loopOf(e.agentId))) await emit($)
    return yield* next(e)
  })

  on('turn.complete', async ($, e, next) => {
    const result = await next(e)
    dropLoop(loopOf(e.agentId))
    if (e.agentId === undefined) mesh.isBusy = false
    await emit($)
    // Not awaited: the follow-up turn may wait for this one to end.
    if (e.agentId === undefined) void followUpUnread($).catch(() => undefined)
    return result
  })

  // Shown only when a person must answer (never for auto mode's own allows);
  // AskUserQuestion comes here too.
  on('classic.PermissionRequest', async ($, e, next) => {
    pending.add(`${loopOf(e.agent_id)}|perm|${e.tool_name}|${stable(e.tool_input)}`)
    await emit($)
    return next(e)
  })

  on('classic.PostToolUse', async ($, e, next) => {
    if (pending.size > 0 && pending.delete(`${loopOf(e.agent_id)}|perm|${e.tool_name}|${stable(e.tool_input)}`)) await emit($)
    return next(e)
  })

  on('classic.PostToolUseFailure', async ($, e, next) => {
    if (pending.size > 0 && pending.delete(`${loopOf(e.agent_id)}|perm|${e.tool_name}|${stable(e.tool_input)}`)) await emit($)
    return next(e)
  })

  on('classic.PermissionDenied', async ($, e, next) => {
    if (pending.size > 0 && pending.delete(`${loopOf(e.agent_id)}|perm|${e.tool_name}|${stable(e.tool_input)}`)) await emit($)
    return next(e)
  })

  on('classic.Elicitation', async ($, e, next) => {
    pending.add(`${loopOf(e.agent_id)}|elic|${e.elicitation_id ?? e.mcp_server_name}`)
    await emit($)
    return next(e)
  })

  on('classic.ElicitationResult', async ($, e, next) => {
    if (pending.delete(`${loopOf(e.agent_id)}|elic|${e.elicitation_id ?? e.mcp_server_name}`)) await emit($)
    return next(e)
  })

  on('session.end', async ($, e, next) => {
    const identity = mesh.identity
    if (identity === undefined) return next(e)
    if (e.reason === 'clear' || e.reason === 'resume') {
      // The process goes on under a new id with no session.start: emit picks
      // the new id up and keeps the agent.
      const result = await next(e)
      isClearing = e.reason === 'clear'
      mesh.isBusy = false
      $.clock.after(300, () => {
        void emit($).catch(() => undefined)
      })
      return result
    }
    // The process ends: stop the refresh, then `ended` is the last write of the chain.
    refresh?.cancel()
    stopMessaging()
    isEnded = true
    const now = Math.floor(await $.clock.now())
    const ended = recordText(
      buildRecord(identity, { sessionId: sid !== '' ? sid : await $.session.id(), state: 'ended', cwd, title, tmux, updatedAt: now }),
    )
    void enqueue($, () => writeAtomic($, recordPath(identity.root, identity.device, identity.agentId), ended))
    void enqueue($, () => removeFallback($, identity.root, identity.pid))
    await settled()
    return next(e)
  })
}
