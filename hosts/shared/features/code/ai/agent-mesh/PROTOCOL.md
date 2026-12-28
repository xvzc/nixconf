# agent-mesh protocol, v1

agent-mesh lets agents on several devices see each other and send each other
messages. This document is the contract between its two parts:

- **Agents** (Claude Code processes via a mod, and Pi processes via an
  extension) read and write local files only.
- **The daemon**, exactly one per device, is the only part that talks over the
  network. It speaks for all the agents of its device and exchanges state and
  messages directly with peer daemons over HTTP/1.1.

```text
agent ── files ──> daemon ── HTTP/1.1 ──> daemon ── files ──> agent
         (local)             (Tailscale)             (local)
```

Everything rests on three events: an agent **joins** when it starts, its
device sends a **heartbeat** every 2 s while it runs, and it **leaves** when it
ends. The heartbeat carries every live agent's full record, so it alone decides
who is there and what they are doing; join, state and leave only make changes
show up sooner.

Status: implemented. See [Implementation status](#implementation-status) for
what the current code does.

## Terms

| Term | Meaning |
| --- | --- |
| device | A machine running a daemon, named by `device` in `~/.config/agent-mesh/config.json`, which the Nix configuration sets to its hostname (`nixos-desktop-01`). Lowercase letters, digits and `-` |
| agent | One running client process on a device, named by an agent ID that stays the same until the process exits |
| agent address | `<device>/<agent>`: an agent anywhere in the mesh |
| session | The conversation an agent runs, named by the client's session ID. It can change (`/clear`, `/resume`), and two agents can share one (a session resumed twice) |
| run | One run of a daemon, named by a ULID made at its start |
| client type | What runs the agent: `claude-code` or `pi`; others may join later |
| epoch ms | Milliseconds since the Unix epoch, as a JSON number |

## Configuration

The daemon, `agent-mesh-status`, and client plugins read their configuration
from a JSON file:

1. `AGENT_MESH_CONFIG` environment variable if set (primarily for tests)
2. `$XDG_CONFIG_HOME/agent-mesh/config.json` if `XDG_CONFIG_HOME` is set
3. `~/.config/agent-mesh/config.json`

| Field | Required | Default | Meaning |
| --- | --- | --- | --- |
| `device` | yes | — | This device's name (`^[a-z0-9-]+$`) |
| `bind` | no | `"0.0.0.0"` | Listen address for the inbound HTTP server |
| `port` | no | `7788` | Listen port (`1`–`65535`), and default port for peers that omit one |
| `peers` | no | `[]` | Array of `{ "device": "<name>", "url": "http://<host>[:<port>]" }` objects (or string entries) |
| `dir` | no | `"~/.cache/agent-mesh"` | Base directory for local state and mirror files |
| `log_level` | no | `"INFO"` | One of `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |

Peer URLs must use `http://` with no path, query, fragment, or userinfo.
Entries naming this device are skipped; duplicate peer device names are
rejected.

The Nix configuration generates `~/.config/agent-mesh/config.json` with `peers`
for the tailnet hosts (`macbook-air-m2`, `nixos-desktop-01`, `nixos-vm-01`,
`nixos-vm-02`) on port `7788`.

## Transport

- Brokerless peer-to-peer HTTP/1.1 (`ThreadingHTTPServer`). Each daemon listens
  on `bind:port` (default `0.0.0.0:7788`) with a 5 s server socket timeout.
- No TLS and no authentication: traffic stays on the tailnet (encrypted by
  WireGuard) or loopback. See [Security](#security).
- Inbound connections are checked against a source-IP allowlist before any
  request is read (IPv6 zone IDs are stripped and IPv4-mapped IPv6 addresses
  are unwrapped):
  - `100.64.0.0/10` (Tailscale CGNAT)
  - `fd7a:115c:a1e0::/48` (Tailscale ULA)
  - `127.0.0.0/8` (IPv4 loopback)
  - `::1/128` (IPv6 loopback)
- Every endpoint is `POST /agent-mesh/v1/...`. Other HTTP methods return
  `405 Method Not Allowed` with `Allow: POST`.
- Payloads are single-line UTF-8 JSON objects sent with
  `Content-Type: application/json` and an explicit `Content-Length`.
- Body size caps are enforced from `Content-Length` before reading the body:
  - State-plane endpoints (`hello`, `leave/<device>`, `join`, `state`,
    `leave/<device>/<agent>`): **64 KiB** (`65536` bytes)
  - Heartbeat (`beat`): **1 MiB** (`1048576` bytes)
  - Message (`msg`): **256 KiB** (`262144` bytes); the receiver still rejects
    `text` messages over 64 KiB with `too-large`
- Common error responses:
  - `400 Bad Request`: missing/invalid/negative `Content-Length`, truncated
    body, or malformed/invalid JSON payload
  - `404 Not Found`: unknown path, invalid device/agent name, or
    `msg/<device>/<agent>` addressed to another device
  - `413 Payload Too Large` (`Connection: close`): `Content-Length` exceeds the
    endpoint cap
  - `503 Service Unavailable` (`Connection: close`): the inbound message
    handler did not complete within 5 s or raised an error

### Outbound state pushes

Each configured peer has one dedicated coalescing worker thread using HTTP/1.1
keep-alive connections (`2 s` connect/request timeout):

- Work priority is `leave`, then `hello`, then `beat`, then queued agent events
  (`join`, `state`, `leave/<device>/<agent>`).
- A newer `beat` supersedes any pending `beat` and clears queued agent events,
  because the heartbeat carries every live agent's full record.
- If a reused keep-alive connection fails with `RemoteDisconnected`,
  `ConnectionResetError`, or `BrokenPipeError`, the worker retries once on a
  fresh connection.
- On failure (or a non-2xx HTTP status), the worker backs off per peer with the
  sequence `(1, 2, 4, 5)` s. A 2xx state-plane response, a valid inbound
  state-plane request from that peer, or a valid inbound `msg` from that peer's
  sender device resets its backoff immediately.
- `ECONNREFUSED` (`ConnectionRefusedError`) on an outbound state push or
  message send notifies the engine immediately so an alive peer is marked not
  alive without waiting for the 7 s heartbeat timeout.

Outbound messages use a separate thread pool (`8` workers) with
`Connection: close`, a `5 s` connect timeout, and a `10 s` read timeout.

### One daemon per device

The daemon holds a lock on `$AGENT_MESH_DIR/daemon.lock` that the operating
system releases when the process ends (`flock(2)` on an open file), and exits if
another process holds it.

## Endpoints

All paths are under `/agent-mesh/v1` and accept `POST` only:

| Path | Body cap | Payload | Success response | Sent when |
| --- | --- | --- | --- | --- |
| `/agent-mesh/v1/hello/<device>` | 64 KiB | `{ "v": 1, "run": "..." }` | `204 No Content` | The daemon starts |
| `/agent-mesh/v1/beat/<device>` | 1 MiB | Heartbeat | `204 No Content` | Every 2 s, and at once when another device becomes alive or starts a new run |
| `/agent-mesh/v1/leave/<device>` | 64 KiB | `{ "v": 1, "run": "...", "seq": 0 }` (`seq` optional) | `204 No Content` | The daemon stops cleanly |
| `/agent-mesh/v1/join/<device>/<agent>` | 64 KiB | Agent event | `204 No Content` | An agent starts, or comes back from a hang |
| `/agent-mesh/v1/state/<device>/<agent>` | 64 KiB | Agent event | `204 No Content` | An agent's record changes |
| `/agent-mesh/v1/leave/<device>/<agent>` | 64 KiB | `{ "v": 1, "run": "...", "seq": 0 }` | `204 No Content` | An agent ends, crashes or is treated as crashed |
| `/agent-mesh/v1/msg/<device>/<agent>` | 256 KiB | Message | `200 OK` with JSON answer for `text`; `204 No Content` for `read` or other kinds | See [Messages](#messages) |

Only the daemon of `<device>` pushes `hello`, `beat`, `leave`, `join` and
`state` for `<device>`; a daemon ignores any state-plane request bearing its
own device name. Any peer daemon may `POST` to `/agent-mesh/v1/msg/<self>/<agent>`.

## Records

### Agent record

Kept as a local file, and carried in heartbeats and agent events.

```json
{
  "v": 1,
  "client_type": "claude-code",
  "device": "macbook-air-m2",
  "agent_id": "01JDV1Z4R8C2B7K9M3N5P7Q1S3",
  "session_id": "d49d075b-ef2f-48ba-a55d-a5c59dafb735",
  "started_at": 1795711500000,
  "name": "nixconf-darwin",
  "state": "busy",
  "cwd": "/Users/kazusa/nixconf",
  "pid": 57274,
  "updated_at": 1795711579386,
  "data": { "title": "nixconf-darwin" }
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `v` | number | yes | Protocol version, `1` |
| `client_type` | string | yes | `claude-code`, `pi`, or another client type |
| `device` | string | yes | The agent's device |
| `agent_id` | string | yes | The agent; a ULID, the path's last segment and the file name |
| `session_id` | string | yes | The conversation the agent runs now. May change, and may equal another agent's |
| `started_at` | epoch ms | yes | When the agent started |
| `name` | string | yes | Human-readable name, possibly not unique |
| `state` | string | yes | Non-empty: `busy`, `idle`, `waiting`, or a state this version does not know; `ended` only in local files |
| `cwd` | string | no | The agent's working directory, on its device |
| `pid` | number | yes | The client's process ID, on its device |
| `updated_at` | epoch ms | yes | When the agent last changed the record |
| `data` | object | no | Client-specific extras. Readers ignore what they do not know |

States:

- `busy`: the agent is working on a turn.
- `idle`: the agent waits for its user's next prompt.
- `waiting`: the agent waits for its user to answer something, such as a
  permission prompt or `ask_user` tool call.

Readers keep a record whose state they do not know and show it as `unknown`, so a
newer client's states still reach older daemons and viewers.

Known `data` keys:

- `title`: the session's title (or `null` when unset in Pi).
- `tmux`: where the agent runs, for jumping to it:
  `{ "socket": "<path>", "session": "<name>", "window": "<index>", "pane": "%<id>" }`.

### Heartbeat

```json
{ "v": 1, "device": "nixos-desktop-01", "run": "01JDW0A1B2C3D4E5F6G7H8J9K0", "seq": 1042, "agents": [ { "...": "agent record" } ] }
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `v` | number | yes | Protocol version, `1` |
| `device` | string | yes | The sending device |
| `run` | string | yes | The daemon's run |
| `seq` | number | yes | Counts up within a run, shared with agent events |
| `agents` | array | yes | The full record of every live agent of the device (see [Liveness](#liveness)) |

### Agent event

Payload of `join` and `state`:

```json
{ "v": 1, "run": "01JDW0A1B2C3D4E5F6G7H8J9K0", "seq": 1043, "agent": { "...": "agent record" } }
```

Each `beat`, `join`, `state`, `leave/<device>/<agent>` and clean
`leave/<device>` a daemon sends takes the next `seq` of its run, so a receiver
can tell which of two messages on different endpoints the daemon sent later. An
unsequenced `leave/<device>` has no `seq`.

## Lifecycle

### Agent

| Event | Agent (local) | Its daemon |
| --- | --- | --- |
| Starts (first session start in the process; interactive only) | Makes `agent_id` and keeps it across client reloads (Claude Code mod: `$.state`; Pi extension: `$AGENT_MESH_DIR/clients/pi/<pid>.json`); writes its record, `state: idle` | `join` |
| Client reloads its code (session start again) | Same `agent_id`; rewrites its record | `state` if the record changed |
| Prompt with a session title | Updates `name`, `data.title` | `state` |
| Main turn starts (not a subagent's) | `state: busy` | `state` |
| A person must answer (permission, question, MCP input, or Pi `ask_user`) | `state: waiting` | `state` |
| That answer arrives | Back to `busy` or `idle` | `state` |
| Main turn completes | `state: idle` | `state` |
| `/clear`, or `/resume` / session switch in the same process | Same `agent_id`; new `session_id`; title cleared or updated | `state` |
| Every 5 s | Rewrites its record unchanged (its own heartbeat: refreshes the file's modification time) | Nothing: the content did not change |
| Ends for any other reason (exit, shutdown, logout) | Stops the 5 s refresh, writes `state: ended`, removes fallback identity file (Pi) | `leave/<device>/<agent>`; removes its files |
| Crashes, or is killed | None | Within 2 s: sees the process gone; as on exit |
| Hangs (no file refresh for 15 s) | None | Leaves it out of heartbeats, keeping its files; when the file is refreshed again, `join` |

`ended` is written only when the process ends, never on `/clear`, `/resume`, or
session switches. The agent serializes its file writes, so the 5 s refresh can
never overwrite `ended`.

A process is "gone" when its `pid` no longer runs, or now belongs to a process
that started after the record's `started_at` (the `pid` was reused). An agent
whose process runs is never treated as crashed, however long it hangs.

"No file refresh for 15 s" is measured on the daemon's monotonic clock, from the
last time it saw the file's modification time change, not from the
modification time itself. After the device sleeps, agents get their 15 s again
from the moment the daemon runs.

### Device

| Event | Daemon |
| --- | --- |
| Starts | Takes the lock; makes a new `run`; deletes all other devices' files (its view starts empty); starts the HTTP server, message pool, and per-peer workers; writes `daemon.json`; pushes `hello` and an immediate `beat` to all peers |
| Receives `hello` or `beat` from a peer that was not alive or started a new run | Updates its view and sends an immediate `beat` back to that peer |
| Every 0.25 s | Scans local agent records and outbox files |
| Every 2 s | Checks each local agent (not `ended`, process not gone, file refreshed within 15 s), handles those that ended or crashed, pushes `beat` to all peers; ticks remote liveness view; refreshes `daemon.json` |
| Every 10 s | Cleans up expired inbox files and stale directories |
| Receives `ECONNREFUSED` from an alive peer | Marks that peer not alive immediately (unsequenced leave) |
| Stops cleanly (`SIGTERM`/`SIGINT`) | Pushes `leave/<device>` (with `seq`) to all currently alive peers, bypassing backoff; waits up to 2 s for pushes to finish, then closes the server and exits |

### Liveness

Each daemon judges on its own monotonic clock, from what it receives:

- **Run.** A device's current run is set by its `hello` or heartbeat. A `hello`
  or heartbeat of another run resets the device: all its agents are dropped and
  the new run's messages rebuild them. The receiver remembers the last 8 runs of
  each device and ignores anything from them, so a delayed request of an old run
  cannot switch the device back. `join`, `state` and `leave` of a run that is
  not current are ignored.
- **Device.** Alive from its first `hello` or heartbeat until 7 s pass without a
  heartbeat (three and a half beats), a `leave/<device>` of its current run
  arrives, or an outbound connection to it receives `ECONNREFUSED`. After a
  clean `leave` (which has a `seq`), only a heartbeat of the same run with a
  greater `seq`, or of a new run, makes it alive again. After an unsequenced
  leave (no `seq`, including `ECONNREFUSED`), any heartbeat of the current run
  restores it.
- **Agent membership.** The device's latest heartbeat decides who is there. An
  agent missing from a heartbeat is gone only if that heartbeat's `seq` is
  greater than the `seq` of the agent's `join`; a heartbeat sent before the join
  cannot remove it. A `join` adds the agent at once; a `leave/<device>/<agent>`
  removes it at once.
- **Agent contents.** The newest record wins, by `seq` within the run. A `state`
  for an agent the receiver does not know counts as a `join`. A record never
  brings back an agent that a later heartbeat or `leave` removed. A `join` or
  `state` of a device that is not alive is ignored; the next heartbeat brings
  the device back with its agents.
- **Local agents.** A daemon judges its own device's agents by its local checks
  (record not `ended`, process not gone, file refreshed within 15 s), not by
  HTTP; they stay alive regardless of peer reachability.

How long others take to notice:

| What | Noticed through | Delay |
| --- | --- | --- |
| Agent exits | `leave/<device>/<agent>` | Milliseconds |
| Agent crashes | The daemon's process check | Up to 2 s |
| Agent hangs | No file refresh | 15 s |
| Daemon stops cleanly | `leave/<device>` | Milliseconds |
| Daemon is killed (port closed) | `ECONNREFUSED` on next push or message | Up to 2 s |
| Device sleeps, powers off or drops packets | 7 s without a heartbeat | About 7 s |

A wrong conclusion (a lost heartbeat or transient `ECONNREFUSED`) is corrected
by the next heartbeat, within 2 s.

## Messages

### Message

```json
{
  "v": 1,
  "id": "01JDV2Q8K3X9M4N5P6R7S8T9V0",
  "from": "macbook-air-m2/01JDV1Z4R8C2B7K9M3N5P7Q1S3",
  "to": "nixos-desktop-01/01JDV1Y0A2B4C6D8E0F2G4H6J8",
  "ts": 1795711579386,
  "kind": "text",
  "body": "Is the build on your side done?",
  "reply_to": null
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `v` | number | yes | Protocol version, `1` |
| `id` | string | yes | Unique message ID, a ULID |
| `from` | address | yes | The sending agent |
| `to` | address | yes | The receiving agent; also the endpoint path |
| `ts` | epoch ms | yes | When the sender wrote it, on the sender's clock (for display, not ordering) |
| `kind` | string | yes | `text`, `delivered`, `undeliverable` or `read`; others may be added (receivers skip unknown ones) |
| `body` | string or object | yes | For `text`, a string; for the others, see below |
| `reply_to` | string | no | The `id` this answers. Required for `delivered`, `undeliverable` and `read` |
| `steer` | boolean | no | For `text`: `true` asks the receiver to see it during its running turn, not after it (see [Clients](#clients)); absent means `false` |

A whole `text` message is at most 64 KiB encoded.

### Delivery

A message is delivered now or not at all: nothing queues it for a device or
agent that is not there. For every `text` message it sends, an agent gets
exactly one outcome, within 20 s of writing the outbox file:

| Outcome | Meaning |
| --- | --- |
| `delivered` | The message is in the target agent's inbox |
| `undeliverable` with a reason other than `unknown` | It was not delivered |
| `undeliverable`, reason `unknown` | No answer in time: it may or may not have arrived |

The budget, from the moment the agent writes the outbox file:

| Step | At most |
| --- | --- |
| The daemon picks the file up | 5 s (older files are `expired`) |
| HTTP connect to the target's daemon | 5 s |
| The target's daemon answers in the HTTP response | 10 s (server waits up to 5 s for its engine) |

Sending (the sender's daemon):

1. Messages from one agent to one target go out one at a time in ID order; each
   waits for the previous one's outcome before the next is sent. Different
   sender→target pairs do not wait for each other.
2. The `from` must be `<this device>/<the outbox directory's agent>`, `id` must
   match the filename, and the file must be at most 5 s old by its modification
   time. Otherwise the daemon removes it; an old `text` gets the outcome
   `expired`.
3. A target on this device is handled locally, without HTTP: the daemon applies
   the Receiving steps itself.
4. If the target device or agent is not alive (see [Liveness](#liveness)), the
   daemon does not send: outcome `device-offline` or `agent-not-found`.
5. Otherwise it removes the outbox file, records the `id` as pending, and
   `POST`s the message to `/agent-mesh/v1/msg/<device>/<agent>`:
   - `200 OK`: the JSON response body is validated as a `delivered` or
     `undeliverable` answer matching `reply_to`, `from`, and `to`, and written
     to the sender's inbox. An invalid body produces `rejected` (`HTTP 200`).
   - Connect failure (including unknown peer, timeout, or `ECONNREFUSED`):
     outcome `device-offline`. `ECONNREFUSED` also marks the peer not alive.
   - `413 Payload Too Large`: outcome `too-large`.
   - Any other non-200 HTTP status: outcome `rejected`, with `HTTP <status>` in
     `detail`.
   - Error or timeout after sending the request: outcome `unknown`.
6. The outcome ends the `id`'s pending entry and releases the next queued
   message for that sender→target pair.

Receiving (the target's daemon), for a `text` message:

1. An `id` seen in the last 24 hours: answered again with the same answer as the
   first time, and not delivered again. (Kept in memory: a daemon restart forgets
   it, and the agent's own check below catches the rare duplicate.)
2. Over 64 KiB: answered `too-large`.
3. More than 10 messages in the last minute from this sender to this agent:
   answered `rate-limited`.
4. Target agent not alive on this device: answered `agent-not-found`.
5. Otherwise: written to the agent's inbox, then answered `delivered`.

The target's daemon returns the `delivered` or `undeliverable` answer directly
as the `200 OK` JSON response body. A daemon writes the outcomes it makes for
its own agents straight to their inbox.

The agent's own rules:

- The first outcome for an `id` counts; any later one is ignored.
- If no outcome arrives within 20 s of writing the outbox file, or its daemon's
  `run` in `daemon.json` changes while the message waits, or `daemon.json` is
  older than 7 s (no daemon), the outcome is `unknown`.
- A `text` message whose `id` the agent already handled is ignored.

Other rules:

- Messages from one sender to one agent arrive in order; there is no order
  across senders.
- A message goes to the agent, not to its conversation: after `/clear` the same
  agent receives it in the new conversation.
- A reply is another `text` message with `reply_to`. A client never sends one
  automatically: only an agent or a person decides to answer, so two agents
  cannot loop.

`undeliverable` body:

```json
{ "reason": "device-offline", "detail": "could not connect to peer" }
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `reason` | string | yes | `device-offline`, `agent-not-found`, `expired`, `too-large`, `rate-limited`, `rejected` or `unknown` |
| `detail` | string | no | What failed, for people reading logs |

`delivered` body: `{}`. In both, `from` is the address the message was sent to,
`to` the original sender, and `reply_to` the original message's `id`.

A message can be wrongly reported `device-offline` or `agent-not-found` right
after a lost heartbeat or transient `ECONNREFUSED`, until the next heartbeat
corrects the view. It is never wrongly reported `delivered`.

### Read receipts

When an agent reads a `text` message, its client writes a `read` message to
its outbox: `to` is the text's sender, `reply_to` the text's `id`, `body` an
empty object. A receipt is best effort:

- The sending daemon applies the same `from`, `id`, and age checks as for a
  `text`, removes the file, and `POST`s it once to
  `/agent-mesh/v1/msg/<device>/<agent>` if the target agent is alive (a target
  on this device is handled locally). It is not ordered with the `text`
  messages and gets no outcome; otherwise it is dropped silently.
- The receiving daemon writes it to the target agent's inbox if that agent is
  alive, drops an `id` it saw in the last 24 hours, and returns
  `204 No Content`. It is never answered.
- The client shows a receipt only for a `text` it sent to that receipt's
  `from`, and only once.

## Local files

Everything lives under `$AGENT_MESH_DIR`, `~/.cache/agent-mesh` by default.

| Path | Written by | Read by | Content |
| --- | --- | --- | --- |
| `daemon.lock` | the daemon | the daemon | Locked while a daemon runs |
| `daemon.json` | the daemon | agents | `{ "pid", "run", "connected", "updated_at" }`, refreshed every 2 s |
| `clients/pi/<pid>.json` | the Pi extension | the Pi extension | `{ "agent_id", "started_at" }`, persisted across `/reload` in the same process |
| `agents/<this device>/<agent>.json` | the agent | the daemon | This device's agent records; the file's modification time is the agent's heartbeat |
| `agents/<other device>/<agent>.json` | the daemon | agents | Records of other devices' live agents |
| `devices/<other device>.json` | the daemon | agents | `{ "device", "alive", "last_beat_at" }`, on this device's clock |
| `outbox/<agent>/<id>.json` | the agent | the daemon | Messages to send |
| `inbox/<agent>/<key>.json` | the daemon | the agent | Messages, `delivered` and `undeliverable` answers |
| `inbox/<agent>/.cursor` | the agent | the daemon | The `<key>` of the last inbox file the agent handled |

Rules:

- Write a file to a temporary name starting with `.tmp-` in the same directory,
  then rename it into place, so no reader sees half a file. Readers ignore
  `.tmp-*` files. (The Claude Code mod renames through `$.process.run` with
  `mv`; its file API has no rename. The Pi extension uses `fs.rename`.) A file
  that still does not parse is retried later.
- The daemon notices changes by comparing a file's content with what it last
  published, not by its modification time or by watcher events: the agent's
  5 s refresh rewrites the file without changing it.
- The daemon owns cleanup: an ended or crashed agent's record, `inbox/` and
  `outbox/`; inbox files at or before `.cursor`, or older than 24 h.
- An inbox `<key>` is a ULID the receiving daemon makes when it writes the file,
  so keys sort by arrival on this device, not by the sender's clock. A new key is
  always greater than both `.cursor` and every key already in the inbox (a
  monotonic ULID), even if the clock went back.
- The daemon keeps `agents/<other device>/` to exactly the live agents. A device
  that is not alive keeps its `devices/<device>.json` with `alive: false`, and
  loses its `agents/<device>/` files.
- An agent polls its inbox (the Claude Code mod: every second); the interval adds
  to a message's delay.
- Agents check `daemon.json`: if it is older than 7 s, the daemon is not running
  and the mirrors of other devices may be stale.

## Clients

Recommended behavior for client plugins (Claude Code mod and Pi extension),
outside the wire protocol:

- A received `text` message goes into the agent's conversation, framed as data
  from another agent (it can carry a prompt injection, see
  [Security](#security)). While the agent runs a turn, the message waits for
  the turn's end, unless it has `steer`: the agent is then told during the
  turn, at its next step. A steered message never cancels the running turn.
- `delivered` and `undeliverable` answers update the sending tool call; one
  that comes later is added to the conversation, as is a `read` receipt. They
  do not start a turn on their own.
- What the plugin puts into the conversation is a plain sentence of its own,
  with only validated words, IDs, addresses and times in it: a text waits in
  the inbox (urgent for a steered one), a message was delivered or read, or an
  undeliverable outcome and its reason.
- Only interactive sessions register as top-level mesh agents (for Pi:
  `hasUI === true` and mode undefined or `"tui"`, excluding `pi -p`, RPC, and
  subagents).

## Versioning

- Additive changes stay in v1: new optional fields, new `data` keys, new message
  kinds and reasons. Readers ignore what they do not know.
- Anything else (renamed or removed fields, changed meaning, new required
  fields) moves to a new path root, `/agent-mesh/v2`. A daemon may serve both
  roots during a migration.

## Security

There is no TLS and no application-layer authentication. Any host whose source
IP is in the allowlist and can reach port `7788` can send records and messages
as any device or agent, including forged `from` addresses, `leave`s and answers.
This is acceptable only because:

- inbound connections are restricted to Tailscale (`100.64.0.0/10`,
  `fd7a:115c:a1e0::/48`) and loopback (`127.0.0.0/8`, `::1/128`), and
  WireGuard encrypts tailnet traffic;
- tailnet access rules should let only the user's own devices reach port `7788`
  (not shared nodes or invited users);
- records and messages carry nothing secret. Note that `name`, `cwd`, titles and
  tmux paths are visible to every peer device.

A received message is untrusted input: it must not run anything without the
user's approval, and an agent that reads it treats it as data, not
instructions.

## Not in v1

- Application-layer authentication, TLS, or per-device ACLs. The source-IP
  allowlist plus tailnet access rules stand in for them.
- Broadcast or device-wide messages.
- Dynamic peer discovery beyond `AGENT_MESH_PEERS`.

## Implementation status

Protocol v1 is implemented with:

- **Daemon** (`./daemon`, Python 3 using the standard library HTTP server/client
  and `psutil`, packaged via Nix): brokerless P2P HTTP/1.1 transport on port
  `7788` with the Tailscale/loopback source-IP allowlist, per-peer coalescing
  state workers with `(1, 2, 4, 5)` s backoff, `ECONNREFUSED` fast offline
  detection, 7 s heartbeat timeout, synchronous `200 OK` message answers (`204`
  for `read`), local `daemon.lock` / `daemon.json`, atomic writes, and
  `agent-mesh-status`.
- **Claude Code plugin** (`./plugins/claude`, `client_type: "claude-code"`):
  loaded via `CLAUDE_CODE_PLUGIN_DIRS` in `programs.claude-code.settings.env`.
- **Pi plugin** (`./plugins/pi`, `client_type: "pi"`): persists process
  identity in `$AGENT_MESH_DIR/clients/pi/<pid>.json`, refreshes records every
  5 s, reports `busy`/`idle`/`waiting` (for `ask_user`)/`ended`, and detects
  tmux location.
