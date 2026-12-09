import fcntl
import json
import logging
import os
import time
from typing import NamedTuple

import pytest

from agent_mesh import main as main_module
from agent_mesh.config import POLL_S, ROOT
from agent_mesh.engine import Engine
from agent_mesh.files import atomic_write, list_json, read_json
from agent_mesh.mqtt import Connected, Disconnected, Published, Received, Subscribed
from agent_mesh.proc import ProcessStatus
from agent_mesh.ulid import encode
from agent_mesh.wire import (
    build_agent_event,
    build_beat,
    build_hello,
    build_leave,
    build_message,
    encode_payload,
    subscription_filters,
)

SELF = "dev-a"
OTHER = "dev-b"
A = encode(1)  # local agent
L = encode(2)  # another local agent
B = encode(3)  # agent of the other device
RUN_B = encode(900)
OK = (1,) * 7


def topic(suffix):
    return f"{ROOT}/{suffix}"


class Pub(NamedTuple):
    topic: str
    payload: dict
    qos: int
    mid: int


class FakeConnection:
    def __init__(self, sink, will_topic, will_payload):
        self.will_topic = will_topic
        self.will = json.loads(will_payload)
        self.subscribed = None
        self.published: list[Pub] = []
        self.disconnected = False
        self.closed = False
        self._mid = 0

    def subscribe(self, filters):
        self.subscribed = list(filters)

    def publish(self, topic, payload, qos):
        self._mid += 1
        self.published.append(Pub(topic, json.loads(payload), qos, self._mid))
        return self._mid

    def disconnect(self):
        self.disconnected = True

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
    """An engine on a temp directory with a fake connection, a fake clock and a fake process check."""

    def __init__(self, directory):
        self.dir = directory
        self.mono = 1000.0
        # Near the real time, so the mirror's 24 h inbox expiry sees real file times as fresh.
        # Whole seconds, so wall-clock milliseconds compare exactly.
        self.wall0 = float(int(time.time()))
        self.connections: list[FakeConnection] = []
        self.gone = set()
        self.suspect = set()
        self.checks = 0
        self._mtime_ns = time.time_ns()
        self.engine = Engine(
            SELF,
            directory,
            self.connect,
            clock=lambda: self.mono,
            wall_clock=self.wall,
            process_checker=self.check,
            pid=4321,
        )

    def wall(self):
        return self.wall0 + (self.mono - 1000.0)

    def connect(self, sink, will_topic, will_payload):
        connection = FakeConnection(sink, will_topic, will_payload)
        self.connections.append(connection)
        return connection

    def check(self, pid, started_at_ms, identity):
        self.checks += 1
        return ProcessStatus(pid in self.gone, 1.0, pid in self.suspect)

    @property
    def conn(self):
        return self.connections[-1]

    def handle(self, event):
        self.engine.handle(event)

    def ready(self):
        self.engine.start()
        self.handle(Connected(self.conn, 0))
        self.handle(Subscribed(self.conn, OK))

    def advance(self, seconds):
        """Move the clock in poll-sized steps, running the due timers after each, like the loop does."""
        for _ in range(round(seconds / POLL_S)):
            self.mono += POLL_S
            self.engine.run_due()

    def receive(self, suffix, payload):
        raw = payload if isinstance(payload, bytes) else encode_payload(payload)
        self.handle(Received(self.conn, topic(suffix), raw))

    def published(self, suffix=None):
        return [p for p in self.conn.published if suffix is None or p.topic == topic(suffix)]

    def seqs(self):
        return [p.payload["seq"] for p in self.conn.published if "seq" in p.payload]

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

    def remote_device_alive(self, agents=()):
        """dev-b says hello and beats with `agents`."""
        self.receive(f"hello/{OTHER}", build_hello(RUN_B))
        self.receive(f"beat/{OTHER}", build_beat(OTHER, RUN_B, 1, list(agents)))


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def text(number, sender=f"{SELF}/{A}", target=f"{OTHER}/{B}"):
    return build_message(encode(500 + number), sender, target, 1, "text", "hi")


# Connection order.


def test_nothing_is_published_before_ready_then_hello_then_beat(world):
    world.engine.start()
    conn = world.conn
    assert conn.will_topic == topic(f"leave/{SELF}")
    assert conn.will == {"v": 1, "run": world.engine.run_id}

    world.write_agent(make_record())
    world.advance(5)
    assert conn.subscribed is None and conn.published == []

    world.handle(Connected(conn, 0))
    assert conn.subscribed == subscription_filters(SELF)
    assert conn.published == []

    world.handle(Subscribed(conn, OK))
    assert [(p.topic, p.qos) for p in conn.published] == [
        (topic(f"hello/{SELF}"), 1),
        (topic(f"beat/{SELF}"), 0),
    ]
    assert conn.published[0].payload == {"v": 1, "run": world.engine.run_id}
    assert conn.published[1].payload == build_beat(SELF, world.engine.run_id, 1, [make_record()])


def test_beats_every_2_s(world):
    world.ready()
    world.advance(6)
    assert [p.payload["seq"] for p in world.published(f"beat/{SELF}")] == [1, 2, 3, 4]


def test_hello_from_another_device_sends_a_beat_at_once(world):
    world.ready()
    world.advance(0.5)
    world.receive(f"hello/{SELF}", build_hello(encode(5)))
    assert len(world.published(f"beat/{SELF}")) == 1

    world.receive(f"hello/{OTHER}", build_hello(RUN_B))
    beats = world.published(f"beat/{SELF}")
    assert [p.payload["seq"] for p in beats] == [1, 2]
    # The beat timer restarts from the early beat.
    world.advance(1.75)
    assert len(world.published(f"beat/{SELF}")) == 2
    world.advance(0.25)
    assert len(world.published(f"beat/{SELF}")) == 3


def test_refused_subscription_reconnects(world):
    world.engine.start()
    first = world.conn
    world.handle(Connected(first, 0))
    world.handle(Subscribed(first, (1,) * 6 + (0x87,)))
    assert first.disconnected and first.closed and first.published == []
    world.advance(1)
    assert len(world.connections) == 2


def test_missing_suback_reconnects_after_10_s(world):
    world.engine.start()
    first = world.conn
    world.handle(Connected(first, 0))
    world.advance(9.75)
    assert len(world.connections) == 1
    world.advance(0.25)
    assert first.disconnected and first.closed
    world.advance(1)
    assert len(world.connections) == 2


def test_suback_in_time_cancels_the_timeout(world):
    world.ready()
    world.advance(30)
    assert len(world.connections) == 1


def test_connect_failures_back_off(world):
    world.engine.start()
    world.handle(Disconnected(world.conn, None, False))
    world.advance(0.75)
    assert len(world.connections) == 1
    world.advance(0.25)
    assert len(world.connections) == 2
    world.handle(Disconnected(world.conn, None, False))
    world.advance(1.75)
    assert len(world.connections) == 2
    world.advance(0.25)
    assert len(world.connections) == 3


# seq and local agents.


def test_seq_is_shared_and_increasing_across_topics(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(2)
    world.write_agent(make_record(state="busy"))
    world.advance(0.25)
    world.write_agent(make_record(state="ended"))
    world.advance(0.25)
    world.engine.request_stop()
    world.engine.step(0)

    kinds = [p.topic.removeprefix(ROOT + "/").split("/")[0] for p in world.conn.published]
    assert kinds == ["hello", "beat", "join", "beat", "state", "leave", "leave"]
    assert world.seqs() == [1, 2, 3, 4, 5, 6]


def test_local_join_state_leave_with_announce_semantics(world):
    world.engine.start()
    world.write_agent(make_record())
    world.advance(0.25)
    assert world.conn.published == []  # not ready: the next beat carries the agent

    world.handle(Connected(world.conn, 0))
    world.handle(Subscribed(world.conn, OK))
    assert world.published(f"beat/{SELF}")[0].payload["agents"] == [make_record()]

    busy = make_record(state="busy", updated_at=3000)
    world.write_agent(busy)
    world.advance(0.25)
    [state] = world.published(f"state/{SELF}/{A}")
    assert state.payload == build_agent_event(world.engine.run_id, 2, busy)
    assert state.qos == 1

    # Ended at first sight: never announced, so no leave, but its files go.
    world.write_agent(make_record(L, state="ended"))
    (world.dir / "inbox" / L).mkdir(parents=True)
    world.advance(0.25)
    assert world.published(f"leave/{SELF}/{L}") == []
    assert not world.agent_path(L).exists()
    assert not (world.dir / "inbox" / L).exists()

    atomic_write(world.dir / "inbox" / A / f"{encode(7000)}.json", "{}")
    world.write_agent(make_record(state="ended"))
    world.advance(0.25)
    [leave] = world.published(f"leave/{SELF}/{A}")
    assert leave.payload == build_leave(world.engine.run_id, 3)
    assert not world.agent_path(A).exists()
    assert not (world.dir / "inbox" / A).exists()


def test_crashed_agent_leaves_within_2_s_and_process_checks_are_throttled(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(0.25)
    world.gone.add(4242)
    world.advance(2)
    assert len(world.published(f"leave/{SELF}/{A}")) == 1
    # Polled 9 times in 2.25 s, but checked once at first sight and once 2 s later.
    assert world.checks == 2


def test_hung_agent_keeps_its_inbox_through_cleanup(world):
    world.write_agent(make_record())
    atomic_write(world.dir / "inbox" / A / f"{encode(7000)}.json", "{}")
    orphan = encode(8)
    (world.dir / "inbox" / orphan).mkdir(parents=True)
    world.ready()
    world.advance(16)
    assert world.published(f"beat/{SELF}")[-1].payload["agents"] == []  # hung

    world.advance(70)
    assert (world.dir / "inbox" / A / f"{encode(7000)}.json").exists()
    assert not (world.dir / "inbox" / orphan).exists()
    assert world.published(f"leave/{SELF}/{A}") == []

    world.touch_agent(A)
    world.advance(0.25)
    assert len(world.published(f"join/{SELF}/{A}")) == 2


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
    world.receive(f"state/{OTHER}/{B}", build_agent_event(RUN_B, 2, busy))
    assert read_json(agent_file) == busy

    world.receive(f"leave/{OTHER}/{B}", build_leave(RUN_B, 3))
    assert not agent_file.exists()

    world.advance(1)
    world.receive(f"beat/{OTHER}", build_beat(OTHER, RUN_B, 4, []))
    assert read_json(device_file)["last_beat_at"] == int(world.wall() * 1000)

    world.receive(f"leave/{OTHER}", build_leave(RUN_B, 5))
    assert read_json(device_file)["alive"] is False


def test_messages_about_own_device_and_invalid_payloads_are_ignored(world):
    world.ready()
    world.receive(f"beat/{SELF}", build_beat(SELF, encode(5), 1, []))
    world.receive(f"beat/{OTHER}", b"not json")
    world.receive("something/else", b"{}")
    assert not (world.dir / "devices" / f"{SELF}.json").exists()
    assert not (world.dir / "devices" / f"{OTHER}.json").exists()


def test_remote_device_times_out_on_the_tick(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])
    world.advance(8)
    assert read_json(world.dir / "devices" / f"{OTHER}.json")["alive"] is False
    assert not (world.dir / "agents" / OTHER).exists()


# Messages.


def test_outbox_message_to_remote_is_published_and_its_outcome_lands_in_the_inbox(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])
    message = text(1)
    outbox_file = world.write_outbox(message)
    world.advance(0.25)
    [sent] = world.published(f"msg/{OTHER}/{B}")
    assert sent.payload == message and sent.qos == 1
    assert not outbox_file.exists()

    world.handle(Published(world.conn, sent.mid, 0))
    answer = build_message(encode(600), f"{OTHER}/{B}", f"{SELF}/{A}", 2, "delivered", {}, message["id"])
    world.receive(f"msg/{SELF}/{A}", answer)
    assert world.inbox(A) == [answer]


def test_puback_no_matching_subscribers_is_device_offline(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])
    message = text(1)
    world.write_outbox(message)
    world.advance(0.25)
    [sent] = world.published(f"msg/{OTHER}/{B}")
    world.handle(Published(world.conn, sent.mid, 0x10))
    [outcome] = world.inbox(A)
    assert outcome["kind"] == "undeliverable" and outcome["reply_to"] == message["id"]
    assert outcome["body"]["reason"] == "device-offline"


def test_incoming_text_is_delivered_and_answered(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(0.25)
    message = text(1, sender=f"{OTHER}/{B}", target=f"{SELF}/{A}")
    world.receive(f"msg/{SELF}/{A}", message)
    assert world.inbox(A) == [message]
    [answer] = world.published(f"msg/{OTHER}/{B}")
    assert answer.payload["kind"] == "delivered"
    assert answer.payload["reply_to"] == message["id"]
    assert answer.payload["from"] == f"{SELF}/{A}" and answer.payload["to"] == f"{OTHER}/{B}"


def test_incoming_read_is_written_to_the_inbox_and_not_answered(world):
    world.ready()
    world.write_agent(make_record())
    world.advance(0.25)
    receipt = build_message(encode(700), f"{OTHER}/{B}", f"{SELF}/{A}", 2, "read", {}, encode(1))
    world.receive(f"msg/{SELF}/{A}", receipt)
    assert world.inbox(A) == [receipt]
    assert world.published(f"msg/{OTHER}/{B}") == []


def test_outbox_read_to_remote_is_published_without_tracking(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])
    receipt = build_message(encode(700), f"{SELF}/{A}", f"{OTHER}/{B}", 2, "read", {}, encode(1))
    outbox_file = world.write_outbox(receipt)
    world.advance(0.25)
    [sent] = world.published(f"msg/{OTHER}/{B}")
    assert sent.payload == receipt and sent.qos == 1
    assert not outbox_file.exists()
    world.advance(20)
    assert world.inbox(A) == []


def test_message_whose_to_does_not_match_the_topic_is_dropped(world):
    world.ready()
    world.write_agent(make_record())
    world.write_agent(make_record(L))
    world.advance(0.25)
    message = text(1, sender=f"{OTHER}/{B}", target=f"{SELF}/{L}")
    world.receive(f"msg/{SELF}/{A}", message)
    assert world.inbox(A) == [] and world.inbox(L) == []
    assert world.published(f"msg/{OTHER}/{B}") == []


# Disconnects.


def test_disconnect_drops_remotes_and_pending_messages_fail_at_their_deadline(world):
    world.ready()
    world.remote_device_alive([make_record(B, OTHER)])
    first = world.conn
    message = text(1)
    world.write_outbox(message)
    world.advance(0.25)
    [sent] = world.published(f"msg/{OTHER}/{B}")

    world.handle(Disconnected(first, 0x80, False))
    assert first.closed and not first.disconnected
    assert read_json(world.dir / "devices" / f"{OTHER}.json")["alive"] is False
    assert not (world.dir / "agents" / OTHER).exists()
    assert read_json(world.dir / "daemon.json")["connected"] is False

    # A late PUBACK of the old connection is stale.
    world.handle(Published(first, sent.mid, 0))
    world.advance(1)
    second = world.conn
    assert second is not first and second.published == []

    world.advance(3.75)
    assert world.inbox(A) == []
    world.advance(0.25)
    [outcome] = world.inbox(A)
    assert outcome["body"]["reason"] == "unknown"
    assert outcome["reply_to"] == message["id"]


def test_new_connection_repeats_hello_and_beat_with_the_same_run(world):
    world.ready()
    run = world.engine.run_id
    world.handle(Disconnected(world.conn, 0x80, False))
    world.advance(1)
    world.handle(Connected(world.conn, 0))
    world.handle(Subscribed(world.conn, OK))
    assert [p.payload.get("run") for p in world.conn.published] == [run, run]
    assert world.seqs() == [2]


def test_session_taken_over_exits_0_without_reconnecting(world):
    world.ready()
    world.handle(Disconnected(world.conn, 0x8E, True))
    assert world.engine.exit_code == 0
    assert world.conn.closed
    world.advance(10)
    assert len(world.connections) == 1


# Stop.


def test_stop_sends_a_clean_leave_with_seq_then_disconnects(world):
    world.ready()
    world.engine.request_stop()
    world.engine.step(0)
    [leave] = world.published(f"leave/{SELF}")
    assert leave.payload == build_leave(world.engine.run_id, 2) and leave.qos == 1
    assert not world.conn.disconnected

    world.receive(f"hello/{OTHER}", build_hello(RUN_B))
    assert len(world.published(f"beat/{SELF}")) == 1  # no beat after the leave
    world.handle(Published(world.conn, leave.mid, 0))
    assert world.conn.disconnected and world.conn.closed
    assert world.engine.exit_code == 0


def test_stop_disconnects_after_2_s_without_a_puback(world):
    world.ready()
    world.engine.request_stop()
    world.engine.step(0)
    world.advance(1.75)
    assert world.engine.exit_code is None
    world.advance(0.25)
    assert world.conn.disconnected and world.engine.exit_code == 0


def test_stop_before_ready_exits_at_once(world):
    world.engine.request_stop()
    assert world.engine.run() == 0
    assert world.conn.published == []
    assert world.conn.disconnected and world.conn.closed


# daemon.json, timers and the lock.


def test_daemon_json_is_refreshed_every_2_s(world):
    world.engine.start()
    first = read_json(world.dir / "daemon.json")
    assert first == {
        "pid": 4321,
        "run": world.engine.run_id,
        "connected": False,
        "updated_at": int(world.wall() * 1000),
    }
    world.handle(Connected(world.conn, 0))
    world.handle(Subscribed(world.conn, OK))
    assert read_json(world.dir / "daemon.json")["connected"] is True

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
    monkeypatch.setenv("AGENT_MESH_DEVICE", SELF)
    monkeypatch.setenv("AGENT_MESH_BROKER", "broker.invalid")
    monkeypatch.setenv("AGENT_MESH_DIR", str(tmp_path))

    def no_engine(*args, **kwargs):
        raise AssertionError("the engine must not start")

    monkeypatch.setattr(main_module, "Engine", no_engine)
    # flock locks belong to an open file, so a second open of the same file conflicts.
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
    assert "failed to handle Received" in caplog.text
    assert world.engine.exit_code is None
    world.receive(f"hello/{OTHER}", build_hello(RUN_B))


def test_stop_still_exits_after_a_failed_event(world):
    world.ready()
    world.engine._view.beat = lambda *args: 1 / 0
    world.remote_device_alive()
    world.engine.request_stop()
    world.engine.step(0)
    world.handle(Published(world.conn, world.conn.published[-1].mid, 0))
    assert world.engine.exit_code == 0


def test_a_failing_timer_is_logged_and_the_others_still_run(world, caplog):
    world.ready()

    def explode():
        raise OSError("disk")

    world.engine._local.scan = explode
    beats = len(world.published(f"beat/{SELF}"))
    world.advance(2)
    assert "timer poll failed" in caplog.text
    assert world.engine.exit_code is None
    assert len(world.published(f"beat/{SELF}")) == beats + 1


@pytest.mark.parametrize("raw", [b"[" * 100_000, b"[" * 1_000_000 + b"]" * 1_000_000, b"[]", b"7"])
def test_malformed_payloads_leave_the_engine_running(world, raw):
    world.ready()
    world.receive(f"beat/{OTHER}", raw)
    world.receive(f"msg/{SELF}/{A}", raw)
    world.advance(0.25)
    assert world.engine.exit_code is None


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
    assert world.published(f"leave/{SELF}/{A}") == []
    world.advance(2)
    assert len(world.published(f"leave/{SELF}/{A}")) == 1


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
    assert world.published(f"leave/{SELF}/{A}") == []
