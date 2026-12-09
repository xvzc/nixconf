# agent-mesh protocol, v1 (draft)

agent-mesh lets agents on several devices see each other and send each other
messages. This document is the contract between its three parts:

- **Agents** (Claude Code processes, through a mod) read and write local files
  only.
- **The daemon**, exactly one per device, is the only part that talks to MQTT. It
  speaks for all the agents of its device.
- **The broker** only relays. It keeps no state: nothing is retained, and no
  session outlives a connection.

```text
agent ── files ──> daemon ── MQTT ──> broker ── MQTT ──> daemon ── files ──> agent
         (local)                  (Tailscale)                    (local)
```

Everything rests on three events: an agent **joins** when it starts, its
device sends a **heartbeat** every 2 s while it runs, and it **leaves** when it
ends. The heartbeat carries every live agent's full record, so it alone decides
who is there and what they are doing; join, state and leave only make changes
show up sooner.

Status: draft. See [Implementation status](#implementation-status) for what the
current code does.

## Terms

| Term | Meaning |
| --- | --- |
| device | A machine running a daemon, named by `AGENT_MESH_DEVICE`, which the Nix configuration sets to its hostname (`nixos-desktop-01`). Lowercase letters, digits and `-` |
| agent | One running client process on a device, named by an agent ID that stays the same until the process exits |
| agent address | `<device>/<agent>`: an agent anywhere in the mesh |
| session | The conversation an agent runs, named by the client's session ID. It can change (`/clear`, `/resume`), and two agents can share one (a session resumed twice) |
| run | One run of a daemon, named by a ULID made at its start |
| client type | What runs the agent: `claude-code`; others may join later |
| epoch ms | Milliseconds since the Unix epoch, as a JSON number |

## Transport

- MQTT 5 to the broker on the router, `router.tailb7f463.ts.net:1883`.
- No TLS and no authentication: the broker only listens on the tailnet, and
  WireGuard encrypts the traffic. See [Security](#security).
- Every topic is under the root `agent-mesh/v1`.
- Payloads are UTF-8 JSON objects on one line. Nothing is retained.
- Heartbeats use QoS 0 (the next one follows in 2 s). Everything else uses QoS 1,
  and receivers tolerate duplicates.

### Connection

The daemon connects with:

| Setting | Value | Why |
| --- | --- | --- |
| Client ID | `agent-mesh-<device>` | A second connection of the same device takes the first one over |
| Clean Start | 1 | Nothing from a previous connection carries over |
| Session Expiry Interval | 0 | Subscriptions end with the connection, so the broker never queues for an absent daemon |
| Keepalive | 5 s | The broker notices a dead connection within 7.5 s |
| Will | `leave/<device>` with the run, QoS 1, Will Delay 0 | Others learn at once when the connection breaks |

Then, in order: subscribe (see below), wait for the SUBACK, publish `hello`.

If the broker disconnects it with reason `0x8E` (session taken over), another
daemon of this device is connected: this daemon exits and does not reconnect.

## Topics

| Topic | QoS | Payload | Sent when |
| --- | --- | --- | --- |
| `hello/<device>` | 1 | `{ "v": 1, "run": "..." }` | The daemon connects or reconnects |
| `beat/<device>` | 0 | Heartbeat | Every 2 s while connected, and at once after a `hello` from another device |
| `leave/<device>` | 1 | `{ "v": 1, "run": "...", "seq": 0 }`; the Will has no `seq` | The daemon stops cleanly; also its Will |
| `join/<device>/<agent>` | 1 | Agent event | An agent starts, or comes back from a hang |
| `state/<device>/<agent>` | 1 | Agent event | An agent's record changes |
| `leave/<device>/<agent>` | 1 | `{ "v": 1, "run": "...", "seq": 0 }` | An agent ends, crashes or is treated as crashed |
| `msg/<device>/<agent>` | 1 | Message | See [Messages](#messages) |

Only the daemon of `<device>` publishes `hello/`, `beat/`, `leave/`, `join/` and
`state/` topics for `<device>`. Any daemon may publish to `msg/...`.

### Subscriptions

A daemon subscribes to exactly these, and nothing else:

```text
hello/+   beat/+   leave/+   join/+/+   state/+/+   leave/+/+   msg/<self>/+
```

It ignores everything under its own device name except `msg/<self>/+`. It never
subscribes to `#`, and nothing else may hold a subscription matching another
device's `msg/...`: the broker's "no matching subscribers" answer (see
[Delivery](#delivery)) only means something if the target's daemon is the sole
subscriber. A person watching by hand subscribes to `beat/#`, `join/#`,
`state/#`, `leave/#` or `hello/#`. Before v1 goes live, every daemon of the
earlier draft (which subscribes to `agent-mesh/v1/#`) must be stopped.

### One daemon per device

The daemon holds a lock on `$AGENT_MESH_DIR/daemon.lock` that the operating
system releases when the process ends (`flock(2)` on an open file), and exits if
another process holds it. Its MQTT client runs in the same process, so nothing
keeps the connection after the daemon dies. The fixed client ID is the second
line of defense.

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
| `client_type` | string | yes | See [Terms](#terms) |
| `device` | string | yes | The agent's device |
| `agent_id` | string | yes | The agent; a ULID, the topic's last level and the file name |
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
  permission prompt.

Readers keep a record whose state they do not know and show it as `unknown`, so a
newer client's states still reach older daemons and viewers.

Known `data` keys:

- `title`: the session's title.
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
can tell which of two messages on different topics the daemon sent later. The
Will is fixed at connect, so it has no `seq`.

## Lifecycle

### Agent

| Event | Agent (local) | Its daemon |
| --- | --- | --- |
| Starts (first `session.start` in the process; interactive only) | Makes `agent_id` and keeps it across the client's own reloads (the Claude Code mod: `$.state`); writes its record, `state: idle` | `join` |
| Client reloads its code (`session.start` again) | Same `agent_id`; rewrites its record | `state` if the record changed |
| Prompt with a session title | `name`, `data.title` | `state` |
| Main turn starts (not a subagent's) | `state: busy` | `state` |
| A person must answer (permission, question, MCP input) | `state: waiting` | `state` |
| That answer arrives | Back to `busy` or `idle` | `state` |
| Main turn completes | `state: idle` | `state` |
| `/clear`, or `/resume` in the same process | Same `agent_id`; new `session_id`; title cleared after `/clear` | `state` |
| Every 5 s | Rewrites its record unchanged (its own heartbeat: refreshes the file's modification time) | Nothing: the content did not change |
| Ends for any other reason (`session.end`: exit, logout, other) | Stops the 5 s refresh, then writes `state: ended` | `leave/<device>/<agent>`; removes its files |
| Crashes, or is killed | None | Within 2 s: sees the process gone; as on exit |
| Hangs (no file refresh for 15 s) | None | Leaves it out of heartbeats, keeping its files; when the file is refreshed again, `join` |

`ended` is written only when the process ends, never on `/clear` or `/resume`.
The agent serializes its file writes, so the 5 s refresh can never overwrite
`ended`.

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
| Starts | Takes the lock; makes a new `run`; deletes all other devices' files (its view starts empty) |
| Connects or reconnects | Subscribes, then `hello`, then a heartbeat |
| Receives `hello` from another device | Sends its next heartbeat at once |
| Every 2 s | Checks each local agent (not `ended`, process not gone, file refreshed within 15 s), handles those that ended or crashed, sends `beat`; refreshes `daemon.json` |
| Loses its own connection | Treats every other device as not alive at once; its own agents stay alive |
| Stops cleanly | `leave/<device>`, then disconnects |
| Dies or loses the network | The broker sends its Will, `leave/<device>` |

### Liveness

Each daemon judges on its own monotonic clock, from what it receives:

- **Run.** A device's current run is set by its `hello` or heartbeat. A `hello`
  or heartbeat of another run resets the device: all its agents are dropped and
  the new run's messages rebuild them. The receiver remembers the last few runs
  of each device and ignores anything from them, so a delayed message of an old
  run cannot switch the device back. `join`, `state` and `leave` of a run that is
  not current are ignored.
- **Device.** Alive from its first `hello` or heartbeat until 7 s pass without a
  heartbeat (three and a half beats), or a `leave/<device>` of its current run
  arrives. After a clean `leave` (which has a `seq`), only a heartbeat of the same
  run with a greater `seq`, or of a new run, makes it alive again. After a Will
  (no `seq`), any heartbeat of the current run does, so a stale Will is corrected
  by the next heartbeat.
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
  MQTT; they stay alive while it is disconnected.

How long others take to notice:

| What | Noticed through | Delay |
| --- | --- | --- |
| Agent exits | `leave/<device>/<agent>` | Milliseconds |
| Agent crashes | The daemon's process check | Up to 2 s |
| Agent hangs | No file refresh | 15 s |
| Daemon stops, or its process is killed | `leave/<device>`, or the Will on the closed connection | Milliseconds |
| Device sleeps, powers off or loses the network | 7 s without a heartbeat, or the Will after the keepalive | About 7 s |

A wrong conclusion (a stale Will, a lost heartbeat) is corrected by the next
heartbeat, within 2 s.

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
| `to` | address | yes | The receiving agent; also the topic |
| `ts` | epoch ms | yes | When the sender wrote it, on the sender's clock (for display, not ordering) |
| `kind` | string | yes | `text`, `delivered`, `undeliverable` or `read`; others may be added (receivers skip unknown ones) |
| `body` | string or object | yes | For `text`, a string; for the others, see below |
| `reply_to` | string | no | The `id` this answers. Required for `delivered`, `undeliverable` and `read` |
| `steer` | boolean | no | For `text`: `true` asks the receiver to see it during its running turn, not after it (see [Clients](#clients)); absent means `false` |

A whole message is at most 64 KiB encoded.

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
| The broker acknowledges the publish (PUBACK) | 5 s |
| The target's daemon answers | 10 s after the PUBACK |

Sending (the sender's daemon):

1. Messages from one agent to one target go out one at a time in ID order; each
   waits only for the previous one's PUBACK, not for its outcome. Different
   sender→target pairs do not wait for each other.
2. The `from` must be `<this device>/<the outbox directory's agent>`, and the
   file at most 5 s old by its modification time. Otherwise the daemon drops it;
   an old one gets the outcome `expired`.
3. A target on this device is handled locally, without MQTT: the daemon applies
   the Receiving steps itself.
4. If the target agent is not alive (see [Liveness](#liveness)), the daemon does
   not publish: outcome `device-offline` or `agent-not-found`.
5. Otherwise it records the `id` as pending, publishes with QoS 1, and reads the
   PUBACK reason code:
   - `0x00`: the target's daemon has it; wait for its answer.
   - `0x10` (no matching subscribers): the target's daemon went away since its
     last heartbeat. Outcome `device-offline`.
   - Any other code: outcome `rejected`, with the code in `detail`.
   - No PUBACK within 5 s: outcome `unknown`.
6. If no answer comes within 10 s of the PUBACK: outcome `unknown`.
7. The outbox file is removed once the `id` is pending (or the message was
   dropped), so a restart never sends it twice.

An outcome ends the `id`'s pending entry. The sender's daemon passes an answer
from the target to the agent's inbox only while the `id` is pending: a late or
duplicate answer (after `unknown`, or a second copy) is dropped.

Receiving (the target's daemon), for a `text` message:

1. An `id` seen in the last 24 hours: answered again with the same answer as the
   first time, and not delivered again. (Kept in memory: a daemon restart forgets
   it, and the agent's own check below catches the rare duplicate.)
2. Over 64 KiB: answered `too-large`.
3. More than 10 messages in the last minute from this sender to this agent:
   answered `rate-limited`.
4. Target agent not alive on this device: answered `agent-not-found`.
5. Otherwise: written to the agent's inbox, then answered `delivered`.

`delivered` and `undeliverable` messages are answers: they go to the original
sender and are never answered themselves. A daemon writes the outcomes it makes
for its own agents straight to their inbox, without MQTT.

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
{ "reason": "device-offline", "detail": "no heartbeat for 7 s" }
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `reason` | string | yes | `device-offline`, `agent-not-found`, `expired`, `too-large`, `rate-limited`, `rejected` or `unknown` |
| `detail` | string | no | What failed, for people reading logs |

`delivered` body: `{}`. In both, `from` is the address the message was sent to,
`to` the original sender, and `reply_to` the original message's `id`.

A message can be wrongly reported `device-offline` or `agent-not-found` right
after a lost heartbeat or a stale Will, until the next heartbeat corrects the
view. It is never wrongly reported `delivered`.

### Read receipts

When an agent reads a `text` message, its client writes a `read` message to
its outbox: `to` is the text's sender, `reply_to` the text's `id`, `body` an
empty object. A receipt is best effort:

- The sending daemon applies the same `from` and age checks as for a `text`,
  removes the file, and publishes it once with QoS 1 if the target agent is
  alive (a target on this device is handled locally). It is not ordered with
  the `text` messages, waits for no PUBACK, and gets no outcome; otherwise it
  is dropped silently.
- The receiving daemon writes it to the target agent's inbox if that agent is
  alive, and drops an `id` it saw in the last 24 hours. It is never answered.
- The client shows a receipt only for a `text` it sent to that receipt's
  `from`, and only once.

## Local files

Everything lives under `$AGENT_MESH_DIR`, `~/.cache/agent-mesh` by default.

| Path | Written by | Read by | Content |
| --- | --- | --- | --- |
| `daemon.lock` | the daemon | the daemon | Locked while a daemon runs |
| `daemon.json` | the daemon | agents | `{ "pid", "run", "connected", "updated_at" }`, refreshed every 2 s |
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
  `mv`; its file API has no rename.) A file that still does not parse is retried
  later.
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

Recommended behavior for the Claude Code mod, outside the wire protocol:

- A received `text` message goes into the agent's conversation, framed as data
  from another agent (it can carry a prompt injection, see
  [Security](#security)). While the agent runs a turn, the message waits for
  the turn's end, unless it has `steer`: the agent is then told during the
  turn, at its next step. A steered message never cancels the running turn.
- `delivered` and `undeliverable` answers update the sending tool call; one
  that comes later is added to the conversation, as is a `read` receipt. They
  do not start a turn on their own.
- Everything the mod puts into the conversation is an
  `<agent-mesh-event type="…">` element: `message` (a text waits in the
  inbox; `steer="true"` for a steered one), `receipt` (`status="delivered"` or
  `"read"`) or `error` (`reason="…"`, an undeliverable outcome). Attribute
  values are only validated words, IDs, addresses and times.

## Versioning

- Additive changes stay in v1: new optional fields, new `data` keys, new message
  kinds and reasons. Readers ignore what they do not know.
- Anything else (renamed or removed fields, changed meaning, new required
  fields) moves to a new root, `agent-mesh/v2`. A daemon may serve both roots
  during a migration.

## Security

There is no authentication. Anyone who can reach the broker can read every
record and message and publish as any device or agent, including forged `from`
addresses, `leave`s and answers. This is acceptable only because:

- the broker listens only on the tailnet, and the tailnet's access rules should
  let only the user's own devices reach port 1883 on the router (not shared
  nodes or invited users);
- records and messages carry nothing secret. Note that `name`, `cwd`, titles and
  tmux paths are visible to every device.

A received message is untrusted input: it must not run anything without the
user's approval, and an agent that reads it treats it as data, not
instructions.

## Not in v1

- Broker users and ACLs (per-device permissions). Conventions plus the tailnet
  access rules stand in for them.
- Broadcast or device-wide messages.
- Clients other than `claude-code`. Any client can join by writing agent records
  and reading its inbox.

## Implementation status

The current daemon (bash, a `mosquitto_pub` per publish, one `mosquitto_sub`)
and mod implement an earlier draft: retained records named by session ID, a
subscription to `agent-mesh/v1/#`, a `pid` check every 10 s, and none of the
heartbeats, events, messages, lock, `daemon.json` or atomic writes above. The
device name comes from `AGENT_MESH_HOST`.

Before the mod is rewritten, check that `$.state` keeps the agent ID across
`/clear`, `/resume` and a worker respawn, not only a hot reload. If it does not,
the mod keeps the agent ID in a file named by its process ID (`CLAUDE_PID` from
`$.process.hookEnv()`).

v1 replaces the daemon with a small resident Python 3 program using paho-mqtt
(packaged with Nix from nixpkgs): it holds one connection, sends heartbeats on a
timer that nothing else can block, and reads PUBACK reason codes directly.
