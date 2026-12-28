"""The daemon's core: one thread owns all state and timers, fed by HTTP transport events.

HTTP server/worker threads and signal handlers only `post()` events. File I/O, the views,
delivery and state-push scheduling all run on the thread that calls `run()`. Outbound pushes
are handed off to per-peer worker threads or the message pool, so nothing here blocks on
the network.
"""

from collections import deque
import json
import logging
import math
import os
import queue
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional, Protocol

from . import wire
from .config import BEAT_S, OUTBOX_MAX_AGE_S, POLL_S, RECENT_RUNS, STOP_WAIT_S, is_ulid
from .delivery import Action, Receiver, RemoveOutbox, SendHttp, Sender, WriteInbox
from .files import atomic_write, list_json, read_json
from .http import (
    HttpMessageReceived,
    HttpMsgAnswer,
    HttpMsgFailure,
    HttpStateReceived,
    LeaveDone,
    PeerRefused,
)
from .local import DirectorySource, Join, Leave, LocalAgents, State
from .mirror import AgentRef, DeviceChange, Mirror
from .mirror import ViewDiff as MirrorDiff
from .proc import ProcessStatus, check_process
from .ulid import MonotonicUlid
from .view import RemoteView

log = logging.getLogger(__name__)

CLEANUP_S = 10
TIMER_LATE_WARN_S = 0.5
DAEMON_JSON = "daemon.json"


class Transport(Protocol):
    """P2P HTTP transport interface (see `http.HttpTransport`)."""

    def start(self) -> None: ...

    def push_hello(self, path: str, payload: bytes, peers: Optional[Iterable[str]] = None) -> None: ...

    def push_beat(self, path: str, payload: bytes, peers: Optional[Iterable[str]] = None) -> None: ...

    def push_event(self, path: str, payload: bytes) -> None: ...

    def push_leave(self, path: str, payload: bytes, peers: Iterable[str]) -> None: ...

    def send_message(
        self, device: str, path: str, payload: bytes, message_id: Optional[str] = None
    ) -> None: ...

    def close(self) -> None: ...


TransportFactory = Callable[[Callable[[object], None]], Transport]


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
    """Wires the views, the mirror and delivery to the P2P HTTP transport."""

    def __init__(
        self,
        device: str,
        directory: Path,
        transport_factory: TransportFactory,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        ids: Optional[MonotonicUlid] = None,
        process_checker: Callable[[int, float, Optional[float]], ProcessStatus] = check_process,
        pid: Optional[int] = None,
    ) -> None:
        self._device = device
        self._directory = Path(directory)
        self._transport_factory = transport_factory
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

        self._transport: Optional[Transport] = None
        self._ready = False
        # One seq per run, shared by every beat, join, state, agent leave and clean device leave.
        self._seq = 0
        self._last_beat_at: dict[str, int] = {}
        self._peer_runs: dict[str, str] = {}
        self._peer_recent_runs: dict[str, deque[str]] = {}
        self._stopping = False
        # Due times on the monotonic clock: the periodic timers below, plus "stop".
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
        self._transport = self._transport_factory(self.post)
        self._transport.start()
        self._ready = True
        now = self._clock()
        self._timers.update(
            poll=now, beat=now + BEAT_S, tick=now + BEAT_S, cleanup=now + CLEANUP_S
        )
        self._write_daemon_json()
        log.info("ready: run %s", self.run_id)
        hello_path = wire.build_path(wire.HELLO, self._device)
        hello_payload = wire.encode_payload(wire.build_hello(self.run_id))
        self._transport.push_hello(hello_path, hello_payload)
        self._send_beat()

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
            if isinstance(event, HttpMessageReceived) and not event.future.done():
                event.future.set_exception(RuntimeError("engine stopped"))
            return
        try:
            self._dispatch(event)
        except Exception as err:
            if isinstance(event, HttpMessageReceived) and not event.future.done():
                event.future.set_exception(err)
            log.exception("failed to handle %s; dropping it", type(event).__name__)

    def _dispatch(self, event: object) -> None:
        if isinstance(event, StopRequested):
            self._begin_stop()
        elif isinstance(event, LeaveDone):
            if self._stopping:
                self._finish_stop()
        elif isinstance(event, HttpStateReceived):
            self._on_state_received(event)
        elif isinstance(event, HttpMessageReceived):
            self._on_message_received(event)
        elif isinstance(event, HttpMsgAnswer):
            self._perform(self._sender.on_http_answer(event.message_id, event.raw_body))
        elif isinstance(event, HttpMsgFailure):
            self._perform(
                self._sender.on_http_failure(
                    event.message_id, event.kind, event.status, event.detail
                )
            )
        elif isinstance(event, PeerRefused):
            self._on_peer_refused(event)

    def run_due(self) -> None:
        if self.exit_code is not None:
            return
        now = self._clock()
        if self._timers.get("stop", math.inf) <= now:
            log.warning("leave pushes did not complete within %s s; shutting down", STOP_WAIT_S)
            self._finish_stop()
            return
        for name, (interval, work) in self._periodic.items():
            due = self._timers[name]
            if due > now:
                continue
            if now - due > TIMER_LATE_WARN_S:
                log.warning("timer %s ran %.2f s late", name, now - due)
            self._timers[name] = due + interval if due + interval > now else now + interval
            self._guarded(name, work)

    @staticmethod
    def _guarded(name: str, work: Callable[[], None]) -> None:
        """Run a timer's work; a failure is logged and the work is tried again at its next due time."""
        try:
            work()
        except Exception:
            log.exception("timer %s failed", name)

    def _next_wakeup(self) -> float:
        return min(self._timers.values())

    # Stop.

    def _begin_stop(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        self._ready = False
        log.info("stopping")
        alive = self._view.alive_devices()
        if not alive or self._transport is None:
            self._finish_stop()
            return
        self._seq += 1
        path = wire.build_path(wire.LEAVE_DEVICE, self._device)
        payload = wire.encode_payload(wire.build_leave(self.run_id, self._seq))
        self._transport.push_leave(path, payload, alive)
        self._timers["stop"] = self._clock() + STOP_WAIT_S

    def _finish_stop(self) -> None:
        self._timers.pop("stop", None)
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        self._ready = False
        self.exit_code = 0

    # State pushes.

    def _send_beat(self, peers: Optional[Iterable[str]] = None) -> None:
        if not self._ready or self._transport is None:
            return
        self._seq += 1
        records = self._local.alive_records()
        path = wire.build_path(wire.BEAT, self._device)
        payload = wire.encode_payload(wire.build_beat(self._device, self.run_id, self._seq, records))
        self._transport.push_beat(path, payload, peers=peers)
        if peers is None:
            self._timers["beat"] = self._clock() + BEAT_S

    def _push_event_numbered(self, path: str, build: Callable[[int], dict]) -> None:
        if not self._ready or self._transport is None:
            return
        self._seq += 1
        self._transport.push_event(path, wire.encode_payload(build(self._seq)))

    # Inbound events.

    def _is_new_run(self, device: str, run: str) -> bool:
        prev = self._peer_runs.get(device)
        recent = self._peer_recent_runs.get(device)
        return run != prev and (recent is None or run not in recent)

    def _record_run(self, device: str, run: str) -> None:
        prev = self._peer_runs.get(device)
        if prev is not None and prev != run:
            recent = self._peer_recent_runs.setdefault(device, deque(maxlen=RECENT_RUNS))
            recent.append(prev)
        self._peer_runs[device] = run

    def _on_state_received(self, event: HttpStateReceived) -> None:
        topic = event.topic
        payload = event.payload
        device = topic.device
        if device == self._device:
            return
        try:
            self._apply_to_view(topic, payload)
        except wire.WireError as error:
            log.debug("ignoring %s: %s", topic, error)
            return
        self._sync_mirror()

    def _apply_to_view(self, topic: wire.Topic, payload: dict) -> None:
        device = topic.device
        if topic.kind == wire.HELLO:
            wire.validate_hello(payload)
            run = payload["run"]
            was_alive = self._view.is_device_alive(device)
            is_new_run = self._is_new_run(device, run)
            self._view.hello(device, run)
            if self._view.is_device_alive(device):
                if is_new_run:
                    self._record_run(device, run)
                if not was_alive or is_new_run:
                    self._send_beat(peers=[device])
        elif topic.kind == wire.BEAT:
            wire.validate_beat(payload, device)
            run = payload["run"]
            was_alive = self._view.is_device_alive(device)
            is_new_run = self._is_new_run(device, run)
            self._view.beat(device, run, payload["seq"], payload["agents"])
            if self._view.is_device_alive(device):
                if is_new_run:
                    self._record_run(device, run)
                if not was_alive or is_new_run:
                    self._send_beat(peers=[device])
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

    def _on_message_received(self, event: HttpMessageReceived) -> None:
        topic = event.topic
        if topic.device != self._device:
            event.future.set_result(None)
            return
        try:
            wire.validate_message(wire.decode_payload(event.raw), topic.device, topic.agent)
        except wire.WireError as error:
            log.debug("ignoring message on %s: %s", topic.agent, error)
            event.future.set_result(None)
            return
        writes, answer = self._receiver.handle(event.raw)
        self._perform(writes)
        if answer is not None:
            self._log_outcome(answer)
        event.future.set_result(answer)

    def _on_peer_refused(self, event: PeerRefused) -> None:
        device = event.device
        if not self._view.is_device_alive(device):
            return
        run = self._peer_runs.get(device)
        if run is None:
            return
        self._view.device_leave(device, run, seq=None)
        self._sync_mirror()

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
                self._push_event_numbered(
                    wire.build_path(wire.JOIN, self._device, agent),
                    lambda seq: wire.build_agent_event(self.run_id, seq, event.record),
                )
            elif isinstance(event, State):
                agent = event.record["agent_id"]
                self._push_event_numbered(
                    wire.build_path(wire.STATE, self._device, agent),
                    lambda seq: wire.build_agent_event(self.run_id, seq, event.record),
                )
            elif isinstance(event, Leave):
                log.info("agent %s left (%s)", event.agent_id, event.reason)
                if event.announced:
                    self._push_event_numbered(
                        wire.build_path(wire.LEAVE_AGENT, self._device, event.agent_id),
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
            if isinstance(action, SendHttp):
                if not self._ready or self._transport is None:
                    log.debug("not ready; not sending to %s%s", action.device, action.path)
                    continue
                self._transport.send_message(
                    action.device, action.path, action.payload, message_id=action.message_id
                )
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
