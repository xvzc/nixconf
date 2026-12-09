"""The daemon's core: one thread owns all state and timers, fed by MQTT events.

paho's network thread and the signal handlers only `post()` events. File I/O, the views,
delivery and publishing all run on the thread that calls `run()`. A publish only hands
bytes to paho, so nothing here waits on the network, and no event can hold up the
heartbeat for longer than it takes to handle one.
"""

import json
import logging
import math
import os
import queue
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Protocol

from .config import BEAT_S, OUTBOX_MAX_AGE_S, POLL_S, RECONNECT_BACKOFF, is_ulid
from .delivery import Action, Publish, Receiver, RemoveOutbox, Sender, WriteInbox
from .files import atomic_write, list_json, read_json
from .local import DirectorySource, Join, Leave, LocalAgents, State
from .mirror import AgentRef, DeviceChange, Mirror
from .mirror import ViewDiff as MirrorDiff
from .mqtt import Connected, Disconnected, Published, Received, Subscribed
from .proc import ProcessStatus, check_process
from .ulid import MonotonicUlid
from .view import RemoteView
from . import wire

log = logging.getLogger(__name__)

CLEANUP_S = 10
STOP_PUBACK_WAIT_S = 2
SUBACK_WAIT_S = 10
TIMER_LATE_WARN_S = 0.5
SESSION_TAKEN_OVER = 0x8E
DAEMON_JSON = "daemon.json"


class Connection(Protocol):
    """One connection attempt (see `mqtt.MqttConnection`); its events name it as their `connection`."""

    def subscribe(self, filters: list[str]) -> None: ...

    def publish(self, topic: str, payload: bytes, qos: int) -> int: ...

    def disconnect(self) -> None: ...

    def close(self) -> None: ...


# Opens a connection that reports to the sink, with the given Will topic and payload.
Connector = Callable[[Callable[[object], None], str, bytes], Connection]


@dataclass(frozen=True)
class StopRequested:
    """SIGTERM or SIGINT: leave cleanly and exit."""


class _Liveness:
    """`delivery.Liveness` over the remote view and the local agents."""

    def __init__(self, view: RemoteView, local: LocalAgents) -> None:
        self._view = view
        self._local = local

    def is_device_alive(self, device: str) -> bool:
        return self._view.is_device_alive(device)

    def has_agent(self, device: str, agent: str) -> bool:
        return self._view.has_agent(device, agent)

    def is_local_agent_alive(self, agent: str) -> bool:
        return self._local.is_alive(agent)


class _ThrottledProcessCheck:
    """Runs each process check at most once per beat; local files are scanned every poll.

    A suspect pid (possibly reused, possibly a clock step) counts as gone only when two consecutive
    checks both say so; until then the process counts as running.
    """

    def __init__(
        self,
        check: Callable[[int, float, Optional[float]], ProcessStatus],
        clock: Callable[[], float],
    ) -> None:
        self._check = check
        self._clock = clock
        self._results: dict[tuple, tuple[float, ProcessStatus]] = {}
        self._suspected: set[tuple] = set()

    def __call__(self, pid: int, started_at_ms: float, identity: Optional[float]) -> ProcessStatus:
        now = self._clock()
        self._results = {
            key: result for key, result in self._results.items() if now - result[0] < BEAT_S
        }
        # Not keyed on `identity`: the first check returns the identity the next call passes in.
        key = (pid, started_at_ms)
        if key not in self._results:
            self._results[key] = (now, self._confirmed(key, self._check(pid, started_at_ms, identity)))
        return self._results[key][1]

    def _confirmed(self, key: tuple, status: ProcessStatus) -> ProcessStatus:
        if not status.suspect:
            self._suspected.discard(key)
            return status
        if key in self._suspected:
            self._suspected.discard(key)
            return ProcessStatus(True, status.identity)
        self._suspected.add(key)
        return status


class Engine:
    """Wires the views, the mirror and delivery to one MQTT connection at a time."""

    def __init__(
        self,
        device: str,
        directory: Path,
        connect: Connector,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        ids: Optional[MonotonicUlid] = None,
        process_checker: Callable[[int, float, Optional[float]], ProcessStatus] = check_process,
        pid: Optional[int] = None,
    ) -> None:
        self._device = device
        self._directory = Path(directory)
        self._connect = connect
        self._clock = clock
        self._wall_clock = wall_clock
        self._ids = ids or MonotonicUlid()
        self._pid = os.getpid() if pid is None else pid
        self.run_id = self._ids.next()
        self.exit_code: Optional[int] = None

        self._events: queue.SimpleQueue = queue.SimpleQueue()
        self._view = RemoteView(device, clock)
        self._local = LocalAgents(
            device,
            DirectorySource(self._agents_dir),
            clock,
            _ThrottledProcessCheck(process_checker, clock),
        )
        self._mirror = Mirror(self._directory, device, self._ids, wall_clock, clock)
        liveness = _Liveness(self._view, self._local)
        self._receiver = Receiver(device, liveness, clock, self._ids, self._wall_ms)
        self._sender = Sender(device, liveness, self._receiver, clock, self._ids, self._wall_ms)

        self._conn: Optional[Connection] = None
        self._ready = False
        self._attempt = 0
        # One seq per run, shared by every beat, join, state, agent leave and clean device leave.
        self._seq = 0
        # mid -> message ID, for the current connection only: a new client reuses mids.
        self._mids: dict[int, str] = {}
        self._last_beat_at: dict[str, int] = {}
        self._stopping = False
        self._stop_mid: Optional[int] = None
        # Due times on the monotonic clock: the periodic timers below, plus "reconnect" and "stop".
        self._timers: dict[str, float] = {}
        self._periodic = {
            "poll": (POLL_S, self._poll),
            "beat": (BEAT_S, self._send_beat),
            "tick": (BEAT_S, self._tick),
            "cleanup": (CLEANUP_S, self._cleanup),
        }

    @property
    def _agents_dir(self) -> Path:
        return self._directory / "agents" / self._device

    def _wall_ms(self) -> int:
        return int(self._wall_clock() * 1000)

    # Driving the engine.

    def post(self, event: object) -> None:
        """Queue an event; safe from any thread and from a signal handler."""
        self._events.put(event)

    def request_stop(self) -> None:
        self.post(StopRequested())

    def run(self) -> int:
        """Start, then handle events and timers until the daemon should exit; return the exit code."""
        self.start()
        while self.exit_code is None:
            self.step(max(0.0, self._next_wakeup() - self._clock()))
        return self.exit_code

    def start(self) -> None:
        self._mirror.start()
        now = self._clock()
        self._timers.update(
            poll=now, beat=now + BEAT_S, tick=now + BEAT_S, cleanup=now + CLEANUP_S
        )
        self._write_daemon_json()
        self._open_connection()

    def step(self, timeout: float) -> None:
        """Wait up to `timeout` seconds for one event, handle it, then run the timers that are due."""
        try:
            event = self._events.get(timeout=timeout)
        except queue.Empty:
            event = None
        if event is not None:
            self.handle(event)
        self.run_due()

    def handle(self, event: object) -> None:
        """Handle one event; one that fails is logged and dropped, not fatal."""
        if self.exit_code is not None:
            return
        try:
            self._dispatch(event)
        except Exception:
            log.exception("failed to handle %s; dropping it", type(event).__name__)

    def _dispatch(self, event: object) -> None:
        if isinstance(event, StopRequested):
            self._begin_stop()
            return
        # Events of a connection already given up are stale.
        if event.connection is not self._conn:
            return
        if isinstance(event, Connected):
            self._on_connected(event)
        elif isinstance(event, Subscribed):
            self._on_subscribed(event)
        elif isinstance(event, Published):
            self._on_published(event)
        elif isinstance(event, Received):
            self._on_received(event)
        elif isinstance(event, Disconnected):
            self._on_disconnected(event)

    def run_due(self) -> None:
        if self.exit_code is not None:
            return
        now = self._clock()
        if self._timers.get("stop", math.inf) <= now:
            log.warning("no PUBACK for the leave within %d s; disconnecting", STOP_PUBACK_WAIT_S)
            self._finish_stop()
            return
        if self._timers.get("suback", math.inf) <= now:
            log.warning("no SUBACK within %d s; reconnecting", SUBACK_WAIT_S)
            del self._timers["suback"]
            self._guarded("suback", self._abandon_connection)
        if self._timers.get("reconnect", math.inf) <= now:
            del self._timers["reconnect"]
            try:
                self._open_connection()
            except Exception:
                log.exception("failed to open a connection; retrying")
                self._timers["reconnect"] = now + RECONNECT_BACKOFF[-1]
        for name, (interval, work) in self._periodic.items():
            due = self._timers[name]
            if due > now:
                continue
            if now - due > TIMER_LATE_WARN_S:
                log.warning("timer %s ran %.2f s late", name, now - due)
            # Set before the work, which may move it (an early beat restarts the beat timer).
            self._timers[name] = due + interval if due + interval > now else now + interval
            self._guarded(name, work)
        deadline = self._sender.next_deadline()
        if deadline is not None and deadline <= now:
            self._guarded("deliveries", lambda: self._perform(self._sender.tick()))

    @staticmethod
    def _guarded(name: str, work: Callable[[], None]) -> None:
        """Run a timer's work; a failure is logged and the work is tried again at its next due time."""
        try:
            work()
        except Exception:
            log.exception("timer %s failed", name)

    def _next_wakeup(self) -> float:
        deadline = self._sender.next_deadline()
        return min([*self._timers.values(), *([deadline] if deadline is not None else [])])

    # Connection.

    def _open_connection(self) -> None:
        will = wire.encode_payload(wire.build_leave(self.run_id))
        self._conn = self._connect(self.post, wire.build_topic(wire.LEAVE_DEVICE, self._device), will)

    def _on_connected(self, event: Connected) -> None:
        if event.reason_code >= 0x80:
            log.warning("broker refused the connection: reason 0x%02X", event.reason_code)
            self._lose_connection()
            return
        log.info("connected; subscribing")
        self._conn.subscribe(wire.subscription_filters(self._device))
        self._timers["suback"] = self._clock() + SUBACK_WAIT_S

    def _abandon_connection(self) -> None:
        """Give up a connection whose subscription never completed."""
        self._conn.disconnect()
        self._lose_connection()

    def _on_subscribed(self, event: Subscribed) -> None:
        self._timers.pop("suback", None)
        expected = len(wire.subscription_filters(self._device))
        if len(event.reason_codes) != expected or any(code >= 0x80 for code in event.reason_codes):
            log.error("subscription refused: %s", ", ".join(f"0x{c:02X}" for c in event.reason_codes))
            self._conn.disconnect()
            self._lose_connection()
            return
        self._ready = True
        self._attempt = 0
        log.info("ready: run %s", self.run_id)
        self._publish(wire.build_topic(wire.HELLO, self._device), wire.build_hello(self.run_id), 1)
        self._send_beat()
        self._write_daemon_json()

    def _on_disconnected(self, event: Disconnected) -> None:
        if event.from_server and event.reason_code == SESSION_TAKEN_OVER:
            log.warning("another daemon of %s took the session over (0x8E); exiting", self._device)
            self._conn.close()
            self._conn = None
            self._ready = False
            self.exit_code = 0
            return
        if self._stopping:
            self._finish_stop()
            return
        if event.reason_code is None:
            log.warning("could not connect to the broker")
        else:
            log.warning(
                "disconnected: reason 0x%02X%s",
                event.reason_code,
                " from the broker" if event.from_server else "",
            )
        self._lose_connection()

    def _lose_connection(self) -> None:
        """Give up the current connection, treat every other device as gone, and schedule the next one."""
        was_ready = self._ready
        self._timers.pop("suback", None)
        self._conn.close()
        self._conn = None
        self._ready = False
        self._mids.clear()
        self._view.own_disconnect()
        self._sync_mirror()
        delay = RECONNECT_BACKOFF[min(self._attempt, len(RECONNECT_BACKOFF) - 1)]
        self._attempt += 1
        self._timers["reconnect"] = self._clock() + delay
        log.info("reconnecting in %s s", delay)
        if was_ready:
            self._write_daemon_json()

    def _on_published(self, event: Published) -> None:
        if self._stopping and event.mid == self._stop_mid:
            self._finish_stop()
            return
        message_id = self._mids.pop(event.mid, None)
        if message_id is not None:
            self._perform(self._sender.on_puback(message_id, event.reason_code))

    # Stop.

    def _begin_stop(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        log.info("stopping")
        self._timers.pop("reconnect", None)
        self._timers.pop("suback", None)
        if not self._ready:
            self._finish_stop()
            return
        self._seq += 1
        payload = wire.build_leave(self.run_id, self._seq)
        self._stop_mid = self._publish(wire.build_topic(wire.LEAVE_DEVICE, self._device), payload, 1)
        # Nothing more goes out: a beat after the leave would make this device alive again elsewhere.
        self._ready = False
        self._timers["stop"] = self._clock() + STOP_PUBACK_WAIT_S

    def _finish_stop(self) -> None:
        self._timers.pop("stop", None)
        if self._conn is not None:
            self._conn.disconnect()
            self._conn.close()
            self._conn = None
        self._ready = False
        self.exit_code = 0

    # Publishing.

    def _publish(self, topic: str, payload: dict, qos: int) -> int:
        log.debug("publish %s seq=%s", topic, payload.get("seq"))
        return self._conn.publish(topic, wire.encode_payload(payload), qos)

    def _publish_numbered(self, topic: str, build: Callable[[int], dict], qos: int = 1) -> None:
        """Publish with the run's next seq, if the connection is ready; the seq is used only if it is."""
        if not self._ready:
            return
        self._seq += 1
        self._publish(topic, build(self._seq), qos)

    def _send_beat(self) -> None:
        if not self._ready:
            return
        records = self._local.alive_records()
        self._publish_numbered(
            wire.build_topic(wire.BEAT, self._device),
            lambda seq: wire.build_beat(self._device, self.run_id, seq, records),
            qos=0,
        )
        self._timers["beat"] = self._clock() + BEAT_S

    # Received messages.

    def _on_received(self, event: Received) -> None:
        try:
            topic = wire.parse_topic(event.topic)
        except wire.WireError as error:
            log.debug("ignoring message: %s", error)
            return
        if topic.kind == wire.MSG:
            self._on_message(topic, event.payload)
            return
        if topic.device == self._device:
            return
        try:
            self._apply_to_view(topic, wire.decode_payload(event.payload))
        except wire.WireError as error:
            log.debug("ignoring %s: %s", event.topic, error)
            return
        self._sync_mirror()

    def _apply_to_view(self, topic: wire.Topic, payload: dict) -> None:
        device = topic.device
        if topic.kind == wire.HELLO:
            wire.validate_hello(payload)
            self._view.hello(device, payload["run"])
            self._send_beat()
        elif topic.kind == wire.BEAT:
            wire.validate_beat(payload, device)
            self._view.beat(device, payload["run"], payload["seq"], payload["agents"])
        elif topic.kind == wire.LEAVE_DEVICE:
            wire.validate_device_leave(payload)
            self._view.device_leave(device, payload["run"], payload.get("seq"))
        elif topic.kind == wire.JOIN:
            wire.validate_agent_event(payload, device, topic.agent)
            self._view.join(device, payload["run"], payload["seq"], payload["agent"])
        elif topic.kind == wire.STATE:
            wire.validate_agent_event(payload, device, topic.agent)
            self._view.state(device, payload["run"], payload["seq"], payload["agent"])
        elif topic.kind == wire.LEAVE_AGENT:
            wire.validate_agent_leave(payload)
            self._view.agent_leave(device, topic.agent, payload["run"], payload["seq"])

    def _on_message(self, topic: wire.Topic, raw: bytes) -> None:
        if topic.device != self._device:
            return
        try:
            message = wire.validate_message(wire.decode_payload(raw), topic.device, topic.agent)
        except wire.WireError as error:
            log.debug("ignoring message on %s: %s", topic.agent, error)
            return
        if message["kind"] in (wire.TEXT, wire.READ):
            self._perform(self._receiver.handle(raw))
        elif message["kind"] in (wire.DELIVERED, wire.UNDELIVERABLE):
            self._perform(self._sender.on_answer(message))
        else:
            log.debug("skipping message %s of unknown kind", message["id"])

    def _sync_mirror(self) -> None:
        """Write the view's changes to the mirror files."""
        diff = self._view.take_diff()
        if diff.is_empty:
            return
        now_ms = self._wall_ms()
        for device in diff.beaten:
            self._last_beat_at[device] = now_ms
        for device, alive in diff.devices.items():
            log.info("device %s is %s", device, "alive" if alive else "not alive")
        changes = tuple(
            DeviceChange(device, self._view.is_device_alive(device), self._last_beat_at.get(device, 0))
            for device in sorted(set(diff.devices) | set(diff.beaten))
        )
        self._mirror.apply(
            MirrorDiff(
                devices=changes,
                agents_upserted=tuple(diff.agents_added + diff.agents_updated),
                agents_removed=tuple(AgentRef(device, agent) for device, agent in diff.agents_removed),
            )
        )

    # Timers.

    def _poll(self) -> None:
        self._scan_local()
        self._scan_outbox()

    def _scan_local(self) -> None:
        for event in self._local.scan():
            if isinstance(event, Join):
                agent = event.record["agent_id"]
                log.info("agent %s joined", agent)
                self._publish_numbered(
                    wire.build_topic(wire.JOIN, self._device, agent),
                    lambda seq: wire.build_agent_event(self.run_id, seq, event.record),
                )
            elif isinstance(event, State):
                agent = event.record["agent_id"]
                self._publish_numbered(
                    wire.build_topic(wire.STATE, self._device, agent),
                    lambda seq: wire.build_agent_event(self.run_id, seq, event.record),
                )
            elif isinstance(event, Leave):
                log.info("agent %s left (%s)", event.agent_id, event.reason)
                if event.announced:
                    self._publish_numbered(
                        wire.build_topic(wire.LEAVE_AGENT, self._device, event.agent_id),
                        lambda seq: wire.build_leave(self.run_id, seq),
                    )
                (self._agents_dir / f"{event.agent_id}.json").unlink(missing_ok=True)
                self._mirror.end_agent(event.agent_id)

    def _scan_outbox(self) -> None:
        outbox = self._directory / "outbox"
        try:
            agent_dirs = sorted(entry for entry in outbox.iterdir() if entry.is_dir())
        except FileNotFoundError:
            return
        now = self._wall_clock()
        for agent_dir in agent_dirs:
            if not is_ulid(agent_dir.name):
                continue
            for path in list_json(agent_dir):
                try:
                    age = now - path.stat().st_mtime
                except FileNotFoundError:
                    continue
                content = read_json(path)
                if content is None:
                    # Possibly still being written; dropped once it is too old to send anyway.
                    if age > OUTBOX_MAX_AGE_S:
                        log.warning("removing unreadable outbox file %s/%s", agent_dir.name, path.name)
                        path.unlink(missing_ok=True)
                    continue
                try:
                    self._perform(self._sender.submit(agent_dir.name, path.stem, content, age))
                except Exception:
                    # One bad file must not hold back the others on every poll.
                    log.exception("dropping outbox file %s/%s", agent_dir.name, path.name)
                    path.unlink(missing_ok=True)

    def _tick(self) -> None:
        self._view.tick()
        self._sync_mirror()
        self._write_daemon_json()

    def _cleanup(self) -> None:
        self._mirror.cleanup(self._local.known_ids())

    def _write_daemon_json(self) -> None:
        payload = {
            "pid": self._pid,
            "run": self.run_id,
            "connected": self._ready,
            "updated_at": self._wall_ms(),
        }
        atomic_write(self._directory / DAEMON_JSON, json.dumps(payload))

    # Delivery actions.

    def _perform(self, actions: list[Action]) -> None:
        for action in actions:
            if isinstance(action, Publish):
                if not self._ready:
                    # A message's pending deadline reports `unknown`; an answer is lost like any QoS 1 drop.
                    log.debug("not connected; not publishing to %s", action.topic)
                    continue
                mid = self._conn.publish(action.topic, action.payload, 1)
                if action.puback_for is not None:
                    self._mids[mid] = action.puback_for
                else:
                    self._log_outcome(json.loads(action.payload))
            elif isinstance(action, WriteInbox):
                self._mirror.write_inbox(action.agent, action.message)
                if action.message["kind"] != wire.TEXT:
                    self._log_outcome(action.message)
            elif isinstance(action, RemoveOutbox):
                path = self._directory / "outbox" / action.agent / f"{action.message_id}.json"
                path.unlink(missing_ok=True)

    @staticmethod
    def _log_outcome(answer: dict) -> None:
        """`id from to outcome` of the answered message; never its body."""
        outcome = answer["kind"]
        if outcome == wire.UNDELIVERABLE:
            outcome = f"{outcome} {answer['body'].get('reason')}"
        log.info("message %s %s -> %s: %s", answer["reply_to"], answer["to"], answer["from"], outcome)
