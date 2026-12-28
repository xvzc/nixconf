import json
import os

import pytest

from agent_mesh import mirror
from agent_mesh.mirror import AgentRef, DeviceChange, Mirror, ViewDiff
from agent_mesh.ulid import MonotonicUlid, encode

SELF = "dev-a"
OTHER = "dev-b"
AGENT = "01J00000000000000000000001"
AGENT2 = "01J00000000000000000000002"
REMOTE = "01J0000000000000000000000Z"


class Clock:
    def __init__(self, value=1_000_000.0):
        self.value = value

    def __call__(self):
        return self.value


def record(device=OTHER, agent_id=REMOTE, state="idle"):
    return {
        "v": 1,
        "client_type": "claude-code",
        "device": device,
        "agent_id": agent_id,
        "session_id": "s1",
        "started_at": 1,
        "name": "n",
        "state": state,
        "pid": 42,
        "updated_at": 2,
    }


@pytest.fixture
def wall():
    return Clock()


@pytest.fixture
def mono():
    return Clock(0.0)


@pytest.fixture
def m(tmp_path, wall, mono):
    return Mirror(tmp_path, SELF, wall_clock=wall, monotonic=mono)


def names(path):
    return sorted(p.name for p in path.iterdir())


def test_apply_writes_device_and_agent_files(m, tmp_path):
    m.apply(ViewDiff(devices=(DeviceChange(OTHER, True, 123),), agents_upserted=(record(),)))
    assert json.loads((tmp_path / "devices" / f"{OTHER}.json").read_text()) == {
        "device": OTHER,
        "alive": True,
        "last_beat_at": 123,
    }
    assert json.loads((tmp_path / "agents" / OTHER / f"{REMOTE}.json").read_text()) == record()


def test_upsert_replaces_and_removal_deletes(m, tmp_path):
    m.apply(ViewDiff(agents_upserted=(record(),)))
    m.apply(ViewDiff(agents_upserted=(record(state="busy"),)))
    path = tmp_path / "agents" / OTHER / f"{REMOTE}.json"
    assert json.loads(path.read_text())["state"] == "busy"
    m.apply(ViewDiff(agents_removed=(AgentRef(OTHER, REMOTE),)))
    assert not path.exists()
    m.apply(ViewDiff(agents_removed=(AgentRef(OTHER, REMOTE),)))  # already gone is fine


def test_not_alive_device_keeps_file_and_loses_agents(m, tmp_path):
    m.apply(ViewDiff(devices=(DeviceChange(OTHER, True, 1),), agents_upserted=(record(),)))
    m.apply(ViewDiff(devices=(DeviceChange(OTHER, False, 5),)))
    assert not (tmp_path / "agents" / OTHER).exists()
    assert json.loads((tmp_path / "devices" / f"{OTHER}.json").read_text()) == {
        "device": OTHER,
        "alive": False,
        "last_beat_at": 5,
    }


def test_no_tmp_files_left_behind(m, tmp_path):
    m.apply(ViewDiff(devices=(DeviceChange(OTHER, True, 1),), agents_upserted=(record(),)))
    m.write_inbox(AGENT, {"x": 1})
    leftovers = [p for p in tmp_path.rglob("*") if p.name.startswith(".tmp-")]
    assert leftovers == []


@pytest.mark.parametrize("bad", ["../x", "A", "dev/b", "", "dev-b\n"])
def test_invalid_device_names_are_rejected(m, tmp_path, bad):
    with pytest.raises(ValueError):
        m.apply(ViewDiff(devices=(DeviceChange(bad, False, 1),)))
    with pytest.raises(ValueError):
        m.apply(ViewDiff(agents_removed=(AgentRef(bad, REMOTE),)))
    assert list(tmp_path.iterdir()) == []


def test_invalid_agent_ids_are_rejected(m, tmp_path):
    for bad in ("../x", "abc", REMOTE.lower()):
        with pytest.raises(ValueError):
            m.apply(ViewDiff(agents_removed=(AgentRef(OTHER, bad),)))
        with pytest.raises(ValueError):
            m.write_inbox(bad, {})
        with pytest.raises(ValueError):
            m.end_agent(bad)
    with pytest.raises(ValueError):
        m.apply(ViewDiff(agents_upserted=(record(agent_id="../x"),)))
    assert list(tmp_path.iterdir()) == []


def test_own_device_is_refused(m, tmp_path):
    with pytest.raises(ValueError):
        m.apply(ViewDiff(devices=(DeviceChange(SELF, False, 1),)))
    with pytest.raises(ValueError):
        m.apply(ViewDiff(agents_upserted=(record(device=SELF),)))
    assert list(tmp_path.iterdir()) == []


def test_invalid_record_is_refused(m, tmp_path):
    bad = record()
    del bad["pid"]
    with pytest.raises(ValueError):
        m.apply(ViewDiff(agents_upserted=(bad,)))
    assert not (tmp_path / "agents").exists()


def test_inbox_key_is_greater_than_cursor_and_existing_keys(tmp_path, wall, mono):
    ulid = MonotonicUlid(clock_ms=lambda: 1000)
    m = Mirror(tmp_path, SELF, ulid=ulid, wall_clock=wall, monotonic=mono)
    inbox = tmp_path / "inbox" / AGENT
    inbox.mkdir(parents=True)
    high = encode(5000 << 80)
    (inbox / f"{high}.json").write_text("{}")
    cursor = encode(9000 << 80)
    (inbox / ".cursor").write_text(cursor)
    key = m.write_inbox(AGENT, {"a": 1})
    assert key > cursor > high
    assert json.loads((inbox / f"{key}.json").read_text()) == {"a": 1}
    assert m.write_inbox(AGENT, {}) > key


def test_inbox_keys_increase_when_clock_goes_back(tmp_path, wall, mono):
    times = iter([5000, 1000, 1000])
    ulid = MonotonicUlid(clock_ms=lambda: next(times))
    m = Mirror(tmp_path, SELF, ulid=ulid, wall_clock=wall, monotonic=mono)
    keys = [m.write_inbox(AGENT, {}) for _ in range(3)]
    assert keys == sorted(keys) and len(set(keys)) == 3


def test_inbox_ignores_malformed_cursor(m, tmp_path):
    inbox = tmp_path / "inbox" / AGENT
    inbox.mkdir(parents=True)
    (inbox / ".cursor").write_text("garbage")
    assert m.write_inbox(AGENT, {})


def make_inbox_file(tmp_path, agent, key, age_s=0, wall=1_000_000.0):
    path = tmp_path / "inbox" / agent / f"{key}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    os.utime(path, (wall - age_s, wall - age_s))
    return path


def test_cleanup_removes_files_at_or_before_cursor(m, tmp_path):
    k1, k2, k3 = (encode(n << 80) for n in (1, 2, 3))
    files = [make_inbox_file(tmp_path, AGENT, k) for k in (k1, k2, k3)]
    (tmp_path / "inbox" / AGENT / ".cursor").write_text(k2)
    m.cleanup([AGENT])
    assert [p.exists() for p in files] == [False, False, True]
    assert (tmp_path / "inbox" / AGENT / ".cursor").exists()


def test_cleanup_without_cursor_keeps_fresh_files(m, tmp_path):
    path = make_inbox_file(tmp_path, AGENT, encode(1 << 80))
    m.cleanup([AGENT])
    assert path.exists()


def test_cleanup_expires_files_at_24_hours(m, tmp_path):
    just_under = make_inbox_file(tmp_path, AGENT, encode(1 << 80), age_s=mirror.INBOX_TTL_S - 1)
    at_ttl = make_inbox_file(tmp_path, AGENT, encode(2 << 80), age_s=mirror.INBOX_TTL_S)
    m.cleanup([AGENT])
    assert just_under.exists()
    assert not at_ttl.exists()


def test_cleanup_removes_stale_tmp_files_only(m, tmp_path, wall):
    inbox = tmp_path / "inbox" / AGENT
    inbox.mkdir(parents=True)
    old, fresh = inbox / ".tmp-old", inbox / ".tmp-new"
    old.write_text("x")
    fresh.write_text("x")
    os.utime(old, (wall() - 120, wall() - 120))
    os.utime(fresh, (wall(), wall()))
    m.cleanup([AGENT])
    assert not old.exists() and fresh.exists()


def test_orphans_are_removed_after_grace(m, tmp_path, mono):
    for parent in ("inbox", "outbox"):
        (tmp_path / parent / AGENT2).mkdir(parents=True)
        (tmp_path / parent / AGENT2 / "x.json").write_text("{}")
        (tmp_path / parent / AGENT).mkdir(parents=True)
    m.cleanup([AGENT])
    mono.value = 59.9
    m.cleanup([AGENT])
    assert (tmp_path / "inbox" / AGENT2).exists()
    mono.value = 60
    m.cleanup([AGENT])
    for parent in ("inbox", "outbox"):
        assert not (tmp_path / parent / AGENT2).exists()
        assert (tmp_path / parent / AGENT).exists()


def test_orphan_that_returns_restarts_its_grace(m, tmp_path, mono):
    (tmp_path / "inbox" / AGENT2).mkdir(parents=True)
    m.cleanup([])
    mono.value = 50
    m.cleanup([AGENT2])
    mono.value = 100
    m.cleanup([])
    mono.value = 150
    m.cleanup([])
    assert (tmp_path / "inbox" / AGENT2).exists()
    mono.value = 160
    m.cleanup([])
    assert not (tmp_path / "inbox" / AGENT2).exists()


def test_end_agent_removes_inbox_and_outbox(m, tmp_path):
    for parent in ("inbox", "outbox"):
        (tmp_path / parent / AGENT).mkdir(parents=True)
        (tmp_path / parent / AGENT / "x.json").write_text("{}")
        (tmp_path / parent / AGENT2).mkdir(parents=True)
    m.end_agent(AGENT)
    for parent in ("inbox", "outbox"):
        assert not (tmp_path / parent / AGENT).exists()
        assert (tmp_path / parent / AGENT2).exists()


def test_start_clears_other_devices_and_legacy_directories(m, tmp_path):
    own = tmp_path / "agents" / SELF / f"{AGENT}.json"
    own.parent.mkdir(parents=True)
    own.write_text("{}")
    m.apply(ViewDiff(devices=(DeviceChange(OTHER, True, 1),), agents_upserted=(record(),)))
    for legacy in ("sessions", "hosts"):
        (tmp_path / legacy).mkdir()
        (tmp_path / legacy / "x.json").write_text("{}")
    (tmp_path / "daemon.json").write_text("{}")
    inbox_file = make_inbox_file(tmp_path, AGENT, encode(1 << 80))
    m.start()
    assert names(tmp_path / "agents") == [SELF]
    assert own.exists()
    assert names(tmp_path / "devices") == []
    assert not (tmp_path / "sessions").exists() and not (tmp_path / "hosts").exists()
    assert (tmp_path / "daemon.json").exists() and inbox_file.exists()


def test_start_on_empty_directory(m, tmp_path):
    m.start()
    assert list(tmp_path.iterdir()) == []


def test_cleanup_never_touches_own_agents_or_outside_files(m, tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    own = tmp_path / "agents" / SELF / f"{AGENT}.json"
    own.parent.mkdir(parents=True)
    own.write_text("{}")
    # An orphan that is a symlink is unlinked, not followed.
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / AGENT2).symlink_to(outside, target_is_directory=True)
    m.start()
    m.cleanup([AGENT])
    m._monotonic = Clock(1000)
    m.cleanup([AGENT])
    m.end_agent(AGENT)
    assert own.exists()
    assert (outside / "keep.txt").exists()
    assert not (tmp_path / "inbox" / AGENT2).exists()


def test_inbox_and_outbox_of_an_agent_with_a_record_file_are_not_orphans(m, tmp_path, mono):
    record_file = tmp_path / "agents" / SELF / f"{AGENT2}.json"
    record_file.parent.mkdir(parents=True)
    record_file.write_text("{not valid")
    for parent in ("inbox", "outbox"):
        (tmp_path / parent / AGENT2).mkdir(parents=True)
    for now in (0, 60, 600):
        mono.value = now
        m.cleanup([])
    for parent in ("inbox", "outbox"):
        assert (tmp_path / parent / AGENT2).exists()
    record_file.unlink()
    mono.value = 700
    m.cleanup([])
    mono.value = 760
    m.cleanup([])
    assert not (tmp_path / "inbox" / AGENT2).exists()


def test_cleanup_removes_stale_tmp_files_in_agent_outbox_and_client_directories(m, tmp_path, wall):
    directories = [
        tmp_path / "agents" / SELF,
        tmp_path / "outbox" / AGENT,
        tmp_path / "clients" / "claude-code",
        tmp_path / "clients" / "pi",
    ]
    for directory in directories:
        directory.mkdir(parents=True)
        old, fresh, other = directory / ".tmp-old", directory / ".tmp-new", directory / "old.json"
        for path in (old, fresh, other):
            path.write_text("x")
        os.utime(old, (wall() - 120, wall() - 120))
        os.utime(other, (wall() - 120, wall() - 120))
        os.utime(fresh, (wall(), wall()))
    m.cleanup([AGENT])
    for directory in directories:
        assert not (directory / ".tmp-old").exists()
        assert (directory / ".tmp-new").exists()
        assert (directory / "old.json").exists()
