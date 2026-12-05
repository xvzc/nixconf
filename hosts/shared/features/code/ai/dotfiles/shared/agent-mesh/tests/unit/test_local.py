import json

from agent_mesh.local import AgentFile, DirectorySource, Join, Leave, LocalAgents, State
from agent_mesh.proc import ProcessStatus

DEVICE = "dev-a"
AGENT = "01JDV1Z4R8C2B7K9M3N5P7Q1S3"
OTHER = "01JDV1Z4R8C2B7K9M3N5P7Q1S4"


def make_record(agent_id=AGENT, **overrides):
    record = {
        "v": 1,
        "client_type": "claude-code",
        "device": DEVICE,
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


class Fixture:
    """A fake file source, clock and process checker."""

    def __init__(self):
        self.files = {}  # stem -> AgentFile
        self.now = 100.0
        self.gone = set()
        self.agents = LocalAgents(DEVICE, lambda: list(self.files.values()), lambda: self.now, self.check)

    def check(self, pid, started_at_ms, identity):
        return ProcessStatus(pid in self.gone, identity if identity is not None else 1.5)

    def write(self, record, mtime_ns=None, stem=None):
        stem = stem or record["agent_id"]
        previous = self.files.get(stem)
        if mtime_ns is None:
            mtime_ns = (previous.mtime_ns if previous else 0) + 1
        self.files[stem] = AgentFile(stem, mtime_ns, record)

    def touch(self, stem=AGENT):
        old = self.files[stem]
        self.files[stem] = AgentFile(stem, old.mtime_ns + 1, old.content)


def test_join_on_first_sight_then_nothing():
    fx = Fixture()
    record = make_record()
    fx.write(record)
    assert fx.agents.scan() == [Join(record)]
    assert fx.agents.scan() == []
    assert fx.agents.alive_records() == [record]
    assert fx.agents.is_alive(AGENT)


def test_state_only_on_content_change():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    busy = make_record(state="busy", updated_at=3000)
    fx.write(busy)
    assert fx.agents.scan() == [State(busy)]
    assert fx.agents.alive_records() == [busy]


def test_identical_rewrite_publishes_nothing():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    for _ in range(10):
        fx.now += 5
        fx.touch()
        assert fx.agents.scan() == []
    assert fx.agents.is_alive(AGENT)


def test_hang_after_15_s_without_mtime_change():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    fx.now += 15
    assert fx.agents.scan() == []
    assert fx.agents.is_alive(AGENT)
    fx.now += 0.5
    assert fx.agents.scan() == []
    assert not fx.agents.is_alive(AGENT)
    assert fx.agents.alive_records() == []


def test_hung_agent_rejoins_when_its_file_is_refreshed_even_unchanged():
    fx = Fixture()
    record = make_record()
    fx.write(record)
    fx.agents.scan()
    fx.now += 20
    fx.agents.scan()
    fx.touch()
    assert fx.agents.scan() == [Join(record)]
    assert fx.agents.is_alive(AGENT)
    assert fx.agents.scan() == []


def test_hung_agent_with_a_running_process_is_never_left():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    fx.now += 100_000
    assert fx.agents.scan() == []


def test_staleness_counts_from_when_the_daemon_saw_the_mtime_change():
    fx = Fixture()
    fx.write(make_record(), mtime_ns=1)
    fx.agents.scan()
    fx.now += 10
    fx.touch()
    fx.agents.scan()
    fx.now += 10  # 20 s after the first sight, 10 s after the last change
    fx.agents.scan()
    assert fx.agents.is_alive(AGENT)


def test_ended_leaves_with_cleanup():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    fx.write(make_record(state="ended"))
    assert fx.agents.scan() == [Leave(AGENT, "ended", True)]
    assert not fx.agents.is_alive(AGENT)
    fx.files.clear()
    assert fx.agents.scan() == []


def test_ended_before_it_was_announced_is_not_announced():
    fx = Fixture()
    fx.write(make_record(state="ended"))
    assert fx.agents.scan() == [Leave(AGENT, "ended", False)]


def test_gone_process_leaves():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    fx.gone.add(4242)
    assert fx.agents.scan() == [Leave(AGENT, "gone", True)]
    assert fx.agents.alive_records() == []


def test_gone_while_hung_leaves():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    fx.now += 30
    fx.agents.scan()
    fx.gone.add(4242)
    assert fx.agents.scan() == [Leave(AGENT, "gone", True)]


def test_identity_is_passed_back_to_the_checker():
    seen = []

    def checker(pid, started_at_ms, identity):
        seen.append((pid, started_at_ms, identity))
        return ProcessStatus(False, 7.0)

    files = {AGENT: AgentFile(AGENT, 1, make_record())}
    agents = LocalAgents(DEVICE, lambda: list(files.values()), lambda: 0.0, checker)
    agents.scan()
    agents.scan()
    assert seen == [(4242, 1000, None), (4242, 1000, 7.0)]


def test_removed_file_leaves():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    del fx.files[AGENT]
    assert fx.agents.scan() == [Leave(AGENT, "removed", True)]


def test_unparseable_file_is_retried_later():
    fx = Fixture()
    fx.files[AGENT] = AgentFile(AGENT, 1, None)
    assert fx.agents.scan() == []
    record = make_record()
    fx.write(record)
    assert fx.agents.scan() == [Join(record)]


def test_unparseable_file_keeps_a_known_agent_as_it_was():
    fx = Fixture()
    record = make_record()
    fx.write(record)
    fx.agents.scan()
    fx.files[AGENT] = AgentFile(AGENT, 2, None)
    assert fx.agents.scan() == []
    assert fx.agents.alive_records() == [record]
    fx.write(record)
    assert fx.agents.scan() == []


def test_agent_id_must_equal_the_file_stem():
    fx = Fixture()
    fx.write(make_record(agent_id=OTHER), stem=AGENT)
    assert fx.agents.scan() == []
    assert not fx.agents.is_alive(AGENT)
    assert not fx.agents.is_alive(OTHER)


def test_record_of_another_device_is_ignored():
    fx = Fixture()
    fx.write(make_record(device="dev-b"))
    assert fx.agents.scan() == []


def test_record_with_an_unknown_state_is_published():
    fx = Fixture()
    record = make_record(state="sleeping")
    fx.write(record)
    assert fx.agents.scan() == [Join(record)]


def test_invalid_record_is_ignored():
    fx = Fixture()
    fx.write(make_record(state=""))
    assert fx.agents.scan() == []


def test_file_with_a_non_ulid_name_is_ignored():
    fx = Fixture()
    fx.write(make_record(), stem=".tmp-abc")
    fx.write(make_record(), stem="notes")
    assert fx.agents.scan() == []


def test_new_pid_resets_the_identity():
    seen = []

    def checker(pid, started_at_ms, identity):
        seen.append(identity)
        return ProcessStatus(False, 7.0)

    files = {AGENT: AgentFile(AGENT, 1, make_record())}
    agents = LocalAgents(DEVICE, lambda: list(files.values()), lambda: 0.0, checker)
    agents.scan()
    files[AGENT] = AgentFile(AGENT, 2, make_record(pid=999))
    agents.scan()
    assert seen == [None, None]


def test_alive_records_and_events_follow_agent_id_order():
    fx = Fixture()
    a, b = make_record(), make_record(agent_id=OTHER, pid=1)
    fx.write(b)
    fx.write(a)
    assert fx.agents.scan() == [Join(a), Join(b)]
    assert fx.agents.alive_records() == [a, b]


def test_unknown_agent_is_not_alive():
    assert not Fixture().agents.is_alive(AGENT)


def test_directory_source_skips_tmp_files_and_marks_unparseable(tmp_path):
    (tmp_path / f"{AGENT}.json").write_text(json.dumps(make_record()))
    (tmp_path / f".tmp-{OTHER}.json").write_text("{")
    (tmp_path / f"{OTHER}.json").write_text("{")
    (tmp_path / "readme.txt").write_text("x")
    items = DirectorySource(tmp_path)()
    assert [(item.stem, item.content) for item in items] == [(AGENT, make_record()), (OTHER, None)]
    assert all(item.mtime_ns > 0 for item in items)


def test_directory_source_of_a_missing_directory_is_empty(tmp_path):
    assert DirectorySource(tmp_path / "missing")() == []


def test_tracked_agent_with_an_invalid_record_still_gets_its_crash_check():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    fx.write(make_record(state=""))
    assert fx.agents.scan() == []
    fx.gone.add(4242)
    assert fx.agents.scan() == [Leave(AGENT, "gone", True)]


def test_tracked_agent_with_an_unparseable_record_still_gets_its_crash_check():
    fx = Fixture()
    fx.write(make_record())
    fx.agents.scan()
    fx.files[AGENT] = AgentFile(AGENT, 2, None)
    fx.gone.add(4242)
    assert fx.agents.scan() == [Leave(AGENT, "gone", True)]


def test_tracked_agent_with_an_invalid_record_still_hangs_and_keeps_its_last_record():
    fx = Fixture()
    record = make_record()
    fx.write(record)
    fx.agents.scan()
    fx.write(make_record(state=""))
    fx.agents.scan()
    fx.now += 16
    assert fx.agents.scan() == []
    assert not fx.agents.is_alive(AGENT)
    assert fx.agents.known_ids() == [AGENT]
    fx.write(record)
    assert fx.agents.scan() == [Join(record)]


def test_an_invalid_record_is_logged_once_per_change(caplog):
    fx = Fixture()
    fx.write(make_record(state=""))
    for _ in range(3):
        fx.agents.scan()
    assert len(caplog.records) == 1
    fx.write(make_record(state=5))
    fx.agents.scan()
    assert len(caplog.records) == 2
