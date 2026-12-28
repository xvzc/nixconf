import concurrent.futures
import fcntl
import json
import logging
import os
import time
from typing import NamedTuple, Optional

import pytest

from agent_mesh import main as main_module
from agent_mesh.config import POLL_S, ROOT
from agent_mesh.delivery import FAIL_AFTER_SEND, FAIL_CONNECT, FAIL_HTTP_STATUS
from agent_mesh.engine import Engine
from agent_mesh.files import atomic_write, list_json, read_json
from agent_mesh.http import (
    HttpMessageReceived,
    HttpMsgAnswer,
    HttpMsgFailure,
    HttpStateReceived,
    LeaveDone,
    PeerRefused,
)
from agent_mesh.proc import ProcessStatus
from agent_mesh.ulid import encode
from agent_mesh.wire import (
    build_agent_event,
    build_beat,
    build_hello,
    build_leave,
    build_message,
    encode_payload,
    parse_path,
)

SELF = "dev-a"
OTHER = "dev-b"
A = encode(1)  # local agent
L = encode(2)  # another local agent
B = encode(3)  # agent of the other device
RUN_B = encode(900)
RUN_B2 = encode(901)


def url_path(suffix):
    return f"/{ROOT}/{suffix}"


class Push(NamedTuple):
    kind: str  # "hello", "beat", "event", "leave", "msg"
    path: str
    payload: dict
    peers: Optional[tuple[str, ...]] = None
    message_id: Optional[str] = None


class FakeTransport:
    def __init__(self, sink):
        self.sink = sink
        self.started = False
        self.closed = False
        self.pushes: list[Push] = []

    def start(self):
        self.started = True

    def push_hello(self, path, payload, peers=None):
        self.pushes.append(Push("hello", path, json.loads(payload), tuple(peers) if peers is not None else None))

    def push_beat(self, path, payload, peers=None):
        self.pushes.append(Push("beat", path, json.loads(payload), tuple(peers) if peers is not None else None))

    def push_event(self, path, payload):
        self.pushes.append(Push("event", path, json.loads(payload)))

    def push_leave(self, path, payload, peers):
        self.pushes.append(Push("leave", path, json.loads(payload), tuple(peers)))

    def send_message(self, device, path, payload, message_id=None):
        self.pushes.append(Push("msg", path, json.loads(payload), (device,), message_id))

    def close(self):
        self.closed = True


def make_record(agent_id=A, device=SELF, **overrides):
    record = {
        "v": 1,
        "client_type": "claude-code",
        "device": device,
        "agent_id": agent_id,
        "session_id": "s1",
        "started_at": 1000,
        "name": "n",
        "state": "idle",
        "pid": 4242,
        "updated_at": 2000,
    }
    record.update(overrides)
    return record


class World:
    """An engine on a temp directory with a fake transport, a fake clock and a fake process check."""

    def __init__(self, directory):
        self.dir = directory
        self.mono = 1000.0
        self.wall0 = float(int(time.time()))
        self.transport: Optional[FakeTransport] = None
        self.gone = set()
        self.suspect = set()
        self.checks = 0
        self._mtime_ns = time.time_ns()
        self.engine = Engine(
            SELF,
            directory,
            self._make_transport,
            clock=lambda: self.mono,
            wall_clock=self.wall,
            process_checker=self.check,
            pid=4321,
        )

    def wall(self):
        return self.wall0 + (self.mono - 1000.0)

    def _make_transport(self, sink):
        self.transport = FakeTransport(sink)
        return self.transport

    def check(self, pid, started_at_ms, identity):
        self.checks += 1
        return ProcessStatus(pid in self.gone, 1.0, pid in self.suspect)

    def handle(self, event):
        self.engine.handle(event)

    def ready(self):
        self.engine.start()

    def advance(self, seconds):
        """Move the clock in poll-sized steps, running the due timers after each, like the loop does."""
        for _ in range(round(seconds / POLL_S)):
            self.mono += POLL_S
            self.engine.run_due()

    def receive_state(self, suffix, payload):
        topic = parse_path(url_path(suffix))
        self.handle(HttpStateReceived(topic, payload))

    def receive_msg(self, suffix, payload):
        topic = parse_path(url_path(suffix))
        raw = payload if isinstance(payload, bytes) else encode_payload(payload)
        future = concurrent.futures.Future()
        self.handle(HttpMessageReceived(topic, raw, future))
        return future.result(timeout=1.0)

    def pushed(self, suffix=None):
        return [p for p in self.transport.pushes if suffix is None or p.path == url_path(suffix)]

    def seqs(self):
        return [p.payload["seq"] for p in self.transport.pushes if "seq" in p.payload]

    def _next_mtime(self, path):
        self._mtime_ns += 1_000_000
        os.utime(path, ns=(self._mtime_ns, self._mtime_ns))

    def agent_path(self, agent):
        return self.dir / "agents" / SELF / f"{agent}.json"

    def write_agent(self, record):
        path = self.agent_path(record["agent_id"])
        atomic_write(path, json.dumps(record))
        self._next_mtime(path)

    def touch_agent(self, agent):
        self._next_mtime(self.agent_path(agent))

    def write_outbox(self, message):
        _, agent = message["from"].split("/")
        path = self.dir / "outbox" / agent / f"{message['id']}.json"
        atomic_write(path, json.dumps(message))
        os.utime(path, (self.wall(), self.wall()))
        return path

    def inbox(self, agent):
        return [read_json(path) for path in list_json(self.dir / "inbox" / agent)]

    def remote_device_alive(self, agents=(), run=RUN_B):
        """dev-b says hello and beats with `agents`."""
        self.receive_state(f"hello/{OTHER}", build_hello(run))
        self.receive_state(f"beat/{OTHER}", build_beat(OTHER, run, 1, list(agents)))


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def text(number, sender=f"{SELF}/{A}", target=f"{OTHER}/{B}"):
    return build_message(encode(500 + number), sender, target, 1, "text", "hi")


# Startup and beats.


def test_startup_marks_connected_and_pushes_hello_and_beat(world):
    world.ready()
    assert world.transport.started
    assert read_json(world.dir / "daemon.json")["connected"] is True
    assert [(p.kind, p.path) for p in world.transport.pushes] == [
        ("hello", url_path(f"hello/{SELF}")),
        ("beat", url_path(f"beat/{SELF}")),
    ]
    assert world.transport.pushes[0].payload == {"v": 1, "run": world.engine.run_id}
    assert world.transport.pushes[1].payload == build_beat(SELF, world.engine.run_id, 1, [])


def test_beats_every_2_s(world):
    world.ready()
    world.advance(6)
    assert [p.payload["seq"] for p in world.pushed(f"beat/{SELF}")] == [1, 2, 3, 4]


def test_inbound_hello_or_beat_transition_pushes_beat_back_to_peer(world):
    world.ready()
    # Own hello ignored
    world.receive_state(f"hello/{SELF}", build_hello(encode(5)))
    assert len(world.pushed(f"beat/{SELF}")) == 1

    # Peer comes alive via hello -> immediate beat back to peer
    world.receive_state(f"hello/{OTHER}", build_hello(RUN_B))
    beats = world.pushed(f"beat/{SELF}")
    assert len(beats) == 2
    assert beats[1].peers == (OTHER,)

    # Subsequent beat on same run while already alive -> no extra beat
    world.receive_state(f"beat/{OTHER}", build_beat(OTHER, RUN_B, 1, []))
    assert len(world.pushed(f"beat/{SELF}")) == 2

    # Peer restarts with new run via beat -> immediate beat back to peer
    world.receive_state(f"beat/{OTHER}", build_beat(OTHER, RUN_B2, 1, []))
    beats = world.pushed(f"beat/{SELF}")
    assert len(beats) == 3
    assert beats[2].peers == (OTHER,)


def test_peer_refused_marks_alive_peer_offline_and_revival_pushes_beat(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])
    assert read_json(world.dir / "devices" / f"{OTHER}.json")["alive"] is True
    beats_before = len(world.pushed(f"beat/{SELF}"))

    world.handle(PeerRefused(OTHER))
    assert read_json(world.dir / "devices" / f"{OTHER}.json")["alive"] is False
    assert not (world.dir / "agents" / OTHER).exists()

    # Peer recovers with a newer beat on the same run -> transitions not alive -> alive -> beat back
    world.receive_state(f"beat/{OTHER}", build_beat(OTHER, RUN_B, 2, []))
    assert read_json(world.dir / "devices" / f"{OTHER}.json")["alive"] is True
    assert len(world.pushed(f"beat/{SELF}")) == beats_before + 1
    assert world.pushed(f"beat/{SELF}")[-1].peers == (OTHER,)


# seq and local agents.


def test_seq_is_shared_and_increasing_across_paths(world):
    world.ready()
    world.remote_device_alive()
    world.write_agent(make_record())
    world.advance(2)
    world.write_agent(make_record(state="busy"))
    world.advance(0.25)
    world.write_agent(make_record(state="ended"))
    world.advance(0.25)
    world.engine.request_stop()
    world.engine.step(0)

    seqs = world.seqs()
    assert seqs == list(range(1, len(seqs) + 1))
    assert world.transport.pushes[-1].kind == "leave"
    assert world.transport.pushes[-1].peers == (OTHER,)


def test_local_join_state_leave_with_announce_semantics(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(0.25)
    [join] = world.pushed(f"join/{SELF}/{A}")
    assert join.payload == build_agent_event(world.engine.run_id, 2, make_record())

    busy = make_record(state="busy", updated_at=3000)
    world.write_agent(busy)
    world.advance(0.25)
    [state] = world.pushed(f"state/{SELF}/{A}")
    assert state.payload == build_agent_event(world.engine.run_id, 3, busy)

    # Ended at first sight: never announced, so no leave, but its files go.
    world.write_agent(make_record(L, state="ended"))
    (world.dir / "inbox" / L).mkdir(parents=True)
    world.advance(0.25)
    assert world.pushed(f"leave/{SELF}/{L}") == []
    assert not world.agent_path(L).exists()
    assert not (world.dir / "inbox" / L).exists()

    atomic_write(world.dir / "inbox" / A / f"{encode(7000)}.json", "{}")
    world.write_agent(make_record(state="ended"))
    world.advance(0.25)
    [leave] = world.pushed(f"leave/{SELF}/{A}")
    assert leave.payload == build_leave(world.engine.run_id, 4)
    assert not world.agent_path(A).exists()
    assert not (world.dir / "inbox" / A).exists()


def test_crashed_agent_leaves_within_2_s_and_process_checks_are_throttled(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(0.25)
    world.gone.add(4242)
    world.advance(2)
    assert len(world.pushed(f"leave/{SELF}/{A}")) == 1
    assert world.checks == 2


def test_hung_agent_keeps_its_inbox_through_cleanup(world):
    world.write_agent(make_record())
    atomic_write(world.dir / "inbox" / A / f"{encode(7000)}.json", "{}")
    orphan = encode(8)
    (world.dir / "inbox" / orphan).mkdir(parents=True)
    world.ready()
    world.advance(16)
    assert world.pushed(f"beat/{SELF}")[-1].payload["agents"] == []  # hung

    world.advance(70)
    assert (world.dir / "inbox" / A / f"{encode(7000)}.json").exists()
    assert not (world.dir / "inbox" / orphan).exists()
    assert world.pushed(f"leave/{SELF}/{A}") == []

    world.touch_agent(A)
    world.advance(0.25)
    assert len(world.pushed(f"join/{SELF}/{A}")) == 2


# The remote view and the mirror.


def test_view_diff_reaches_the_mirror(world):
    world.ready()
    remote = make_record(B, OTHER)
    world.remote_device_alive([remote])
    device_file = world.dir / "devices" / f"{OTHER}.json"
    agent_file = world.dir / "agents" / OTHER / f"{B}.json"
    assert read_json(agent_file) == remote
    assert read_json(device_file) == {
        "device": OTHER,
        "alive": True,
        "last_beat_at": int(world.wall() * 1000),
    }

    busy = make_record(B, OTHER, state="busy")
    world.receive_state(f"state/{OTHER}/{B}", build_agent_event(RUN_B, 2, busy))
    assert read_json(agent_file) == busy

    world.receive_state(f"leave/{OTHER}/{B}", build_leave(RUN_B, 3))
    assert not agent_file.exists()

    world.advance(1)
    world.receive_state(f"beat/{OTHER}", build_beat(OTHER, RUN_B, 4, []))
    assert read_json(device_file)["last_beat_at"] == int(world.wall() * 1000)

    world.receive_state(f"leave/{OTHER}", build_leave(RUN_B, 5))
    assert read_json(device_file)["alive"] is False


def test_messages_about_own_device_are_ignored(world):
    world.ready()
    world.receive_state(f"beat/{SELF}", build_beat(SELF, encode(5), 1, []))
    assert not (world.dir / "devices" / f"{SELF}.json").exists()


def test_remote_device_times_out_on_the_tick(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])
    world.advance(8)
    assert read_json(world.dir / "devices" / f"{OTHER}.json")["alive"] is False
    assert not (world.dir / "agents" / OTHER).exists()


# Messages.


def test_outbox_message_to_remote_is_sent_and_its_outcome_lands_in_inbox(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])
    message = text(1)
    outbox_file = world.write_outbox(message)
    world.advance(0.25)
    [sent] = world.pushed(f"msg/{OTHER}/{B}")
    assert sent.payload == message and sent.message_id == message["id"]
    assert not outbox_file.exists()

    answer = build_message(encode(600), f"{OTHER}/{B}", f"{SELF}/{A}", 2, "delivered", {}, message["id"])
    world.handle(HttpMsgAnswer(message["id"], encode_payload(answer)))
    assert world.inbox(A) == [answer]


def test_http_failures_map_to_undeliverable_outcomes(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])

    for num, failure, expected_reason in [
        (1, HttpMsgFailure(encode(501), FAIL_CONNECT), "device-offline"),
        (2, HttpMsgFailure(encode(502), FAIL_HTTP_STATUS, status=413), "too-large"),
        (3, HttpMsgFailure(encode(503), FAIL_HTTP_STATUS, status=500), "rejected"),
        (4, HttpMsgFailure(encode(504), FAIL_AFTER_SEND), "unknown"),
    ]:
        msg = text(num)
        world.write_outbox(msg)
        world.advance(0.25)
        world.handle(failure)
    outcomes = world.inbox(A)
    assert [o["body"]["reason"] for o in outcomes] == [
        "device-offline",
        "too-large",
        "rejected",
        "unknown",
    ]


def test_incoming_text_is_delivered_and_answered_synchronously(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(0.25)
    message = text(1, sender=f"{OTHER}/{B}", target=f"{SELF}/{A}")
    answer = world.receive_msg(f"msg/{SELF}/{A}", message)
    assert world.inbox(A) == [message]
    assert answer["kind"] == "delivered"
    assert answer["reply_to"] == message["id"]
    assert answer["from"] == f"{SELF}/{A}" and answer["to"] == f"{OTHER}/{B}"


def test_incoming_read_is_written_to_inbox_and_returns_none(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(0.25)
    receipt = build_message(encode(700), f"{OTHER}/{B}", f"{SELF}/{A}", 2, "read", {}, encode(1))
    answer = world.receive_msg(f"msg/{SELF}/{A}", receipt)
    assert answer is None
    assert world.inbox(A) == [receipt]


def test_outbox_read_to_remote_is_sent_without_tracking(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])
    receipt = build_message(encode(700), f"{SELF}/{A}", f"{OTHER}/{B}", 2, "read", {}, encode(1))
    outbox_file = world.write_outbox(receipt)
    world.advance(0.25)
    [sent] = world.pushed(f"msg/{OTHER}/{B}")
    assert sent.payload == receipt and sent.message_id is None
    assert not outbox_file.exists()


def test_message_whose_to_does_not_match_path_returns_none(world):
    world.ready()
    world.write_agent(make_record())
    world.write_agent(make_record(L))
    world.advance(0.25)
    message = text(1, sender=f"{OTHER}/{B}", target=f"{SELF}/{L}")
    assert world.receive_msg(f"msg/{SELF}/{A}", message) is None
    assert world.inbox(A) == [] and world.inbox(L) == []


# Stop.


def test_stop_sends_clean_leave_to_alive_peers_then_closes(world):
    world.ready()
    world.remote_device_alive()
    world.engine.request_stop()
    world.engine.step(0)
    [leave] = world.pushed(f"leave/{SELF}")
    assert leave.payload == build_leave(world.engine.run_id, 3)
    assert leave.peers == (OTHER,)
    assert not world.transport.closed

    beats_before = len(world.pushed(f"beat/{SELF}"))
    world.receive_state(f"hello/{OTHER}", build_hello(RUN_B2))
    assert len(world.pushed(f"beat/{SELF}")) == beats_before  # no beat after leave

    world.handle(LeaveDone())
    assert world.transport.closed
    assert world.engine.exit_code == 0


def test_stop_closes_after_2_s_without_leave_done(world):
    world.ready()
    world.remote_device_alive()
    world.engine.request_stop()
    world.engine.step(0)
    world.advance(1.75)
    assert world.engine.exit_code is None
    world.advance(0.25)
    assert world.transport.closed and world.engine.exit_code == 0


def test_stop_with_no_alive_peers_exits_at_once(world):
    world.engine.request_stop()
    assert world.engine.run() == 0
    assert world.pushed(f"leave/{SELF}") == []
    assert world.transport.closed


# daemon.json, timers and the lock.


def test_daemon_json_is_refreshed_every_2_s(world):
    world.ready()
    first = read_json(world.dir / "daemon.json")
    assert first == {
        "pid": 4321,
        "run": world.engine.run_id,
        "connected": True,
        "updated_at": int(world.wall() * 1000),
    }
    world.advance(1.75)
    assert read_json(world.dir / "daemon.json")["updated_at"] == first["updated_at"]
    world.advance(0.25)
    assert read_json(world.dir / "daemon.json")["updated_at"] == first["updated_at"] + 2000


def test_start_empties_the_view_of_other_devices(world):
    atomic_write(world.dir / "agents" / OTHER / f"{B}.json", "{}")
    atomic_write(world.dir / "devices" / f"{OTHER}.json", "{}")
    world.engine.start()
    assert not (world.dir / "agents" / OTHER).exists()
    assert not (world.dir / "devices" / f"{OTHER}.json").exists()


def test_late_timer_logs_a_warning(world, caplog):
    world.engine.start()
    world.mono += 3
    with caplog.at_level(logging.WARNING, logger="agent_mesh.engine"):
        world.engine.run_due()
    assert any("late" in record.getMessage() for record in caplog.records)


def test_lock_held_by_another_process_exits_0(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"device": SELF, "dir": str(tmp_path)}), encoding="utf-8")
    monkeypatch.setenv("AGENT_MESH_CONFIG", str(cfg_path))

    def no_engine(*args, **kwargs):
        raise AssertionError("the engine must not start")

    monkeypatch.setattr(main_module, "Engine", no_engine)
    with open(tmp_path / "daemon.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert main_module.main() == 0


def test_lock_is_taken_when_free(tmp_path):
    fd = main_module.acquire_lock(tmp_path / "sub" / "daemon.lock")
    try:
        assert fd is not None
        assert main_module.acquire_lock(tmp_path / "sub" / "daemon.lock") is None
    finally:
        os.close(fd)


# Fault tolerance.


def test_a_failing_event_is_dropped_and_the_engine_goes_on(world, caplog):
    world.ready()

    def explode(*args):
        raise RuntimeError("boom")

    world.engine._view.beat = explode
    world.remote_device_alive()
    assert "failed to handle HttpStateReceived" in caplog.text
    assert world.engine.exit_code is None
    world.receive_state(f"hello/{OTHER}", build_hello(RUN_B))


def test_stop_still_exits_after_a_failed_event(world):
    world.ready()
    world.engine._view.beat = lambda *args: 1 / 0
    world.remote_device_alive()
    world.engine.request_stop()
    world.engine.step(0)
    world.handle(LeaveDone())
    assert world.engine.exit_code == 0


def test_a_failing_timer_is_logged_and_the_others_still_run(world, caplog):
    world.ready()

    def explode():
        raise OSError("disk")

    world.engine._local.scan = explode
    beats = len(world.pushed(f"beat/{SELF}"))
    world.advance(2)
    assert "timer poll failed" in caplog.text
    assert world.engine.exit_code is None
    assert len(world.pushed(f"beat/{SELF}")) == beats + 1


@pytest.mark.parametrize("content", ["[]", '"x"', "7"])
def test_outbox_file_that_is_not_an_object_is_removed_and_the_engine_runs_on(world, content):
    world.ready()
    path = world.dir / "outbox" / A / f"{encode(600)}.json"
    atomic_write(path, content)
    os.utime(path, (world.wall(), world.wall()))
    world.advance(0.5)
    assert world.engine.exit_code is None
    assert not path.exists()


@pytest.mark.parametrize("depth", [100_000, 1_000_000])
def test_deeply_nested_outbox_file_leaves_the_engine_running(world, depth):
    world.ready()
    path = world.dir / "outbox" / A / f"{encode(600)}.json"
    atomic_write(path, "[" * depth + "]" * depth)
    os.utime(path, (world.wall(), world.wall()))
    world.advance(0.5)
    assert world.engine.exit_code is None


# Pid reuse needs two consecutive suspect checks.


def test_a_suspect_pid_is_gone_only_after_two_consecutive_checks(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(0.25)
    world.suspect.add(4242)
    world.advance(2)
    assert world.pushed(f"leave/{SELF}/{A}") == []
    world.advance(2)
    assert len(world.pushed(f"leave/{SELF}/{A}")) == 1


def test_a_suspect_pid_that_recovers_stays(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(0.25)
    world.suspect.add(4242)
    world.advance(2)
    world.suspect.clear()
    world.advance(2)
    world.suspect.add(4242)
    world.advance(2)
    world.touch_agent(A)
    world.advance(0.25)
    assert world.pushed(f"leave/{SELF}/{A}") == []
