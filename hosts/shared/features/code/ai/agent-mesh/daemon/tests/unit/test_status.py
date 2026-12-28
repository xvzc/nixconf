import json
import os

from agent_mesh import status

NOW = 1_800_000_000_000


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


def record(agent_id, state="idle", **extra):
    return {
        "v": 1,
        "agent_id": agent_id,
        "name": extra.pop("name", agent_id.lower()),
        "state": state,
        "cwd": extra.pop("cwd", "/Users/me/project"),
        "updated_at": extra.pop("updated_at", NOW - 90_000),
        "data": extra.pop("data", {"tmux": {"session": "project", "window": "2", "pane": "%3"}}),
        **extra,
    }


def daemon(root, age_ms=1000, connected=True):
    write(root / "daemon.json", {"pid": 1, "run": "R", "connected": connected, "updated_at": NOW - age_ms})


def fresh(path):
    os.utime(path, (NOW / 1000, NOW / 1000))


def test_snapshot_lists_own_agents_by_state_then_name(tmp_path):
    daemon(tmp_path)
    for agent_id, state in [("B", "idle"), ("A", "idle"), ("C", "busy"), ("D", "waiting"), ("E", "ended")]:
        fresh(write(tmp_path / "agents" / "mac" / f"{agent_id}.json", record(agent_id, state)))

    snap = status.load_snapshot(tmp_path, "mac", NOW)

    assert snap.daemon == "healthy"
    (own,) = snap.devices
    assert own.is_self and own.alive
    assert [(a.name, a.state) for a in own.agents] == [("c", "busy"), ("d", "waiting"), ("a", "idle"), ("b", "idle")]
    agent = own.agents[0]
    assert (agent.cwd, agent.tmux, agent.age_ms, agent.hung) == ("~/project", "project:2", 90_000, False)


def test_client_labels_for_pi_and_claude(tmp_path):
    daemon(tmp_path)
    fresh(write(tmp_path / "agents" / "mac" / "A.json", record("A", client_type="pi", data={"mode": "tui", "tmux": {"session": "nixconf", "window": "1", "pane": "%1"}})))
    fresh(write(tmp_path / "agents" / "mac" / "B.json", record("B", client_type="pi", data={"mode": "rpc"})))
    fresh(write(tmp_path / "agents" / "mac" / "C.json", record("C", client_type="claude-code", data={"tmux": {"session": "nixconf", "window": "2", "pane": "%2"}})))

    (own,) = status.load_snapshot(tmp_path, "mac", NOW).devices
    labels = {a.name: a.tmux for a in own.agents}
    assert labels == {"a": "pi:tui", "b": "pi:rpc", "c": "claude"}


def test_unknown_states_are_kept_as_unknown(tmp_path):
    daemon(tmp_path)
    for agent_id, state in [("A", "sleeping"), ("B", "idle"), ("C", ""), ("D", 5)]:
        fresh(write(tmp_path / "agents" / "mac" / f"{agent_id}.json", record(agent_id, state)))

    (own,) = status.load_snapshot(tmp_path, "mac", NOW).devices

    assert [(a.name, a.state) for a in own.agents] == [("b", "idle"), ("a", "unknown")]
    texts = [text_of(line) for line in status.render(status.load_snapshot(tmp_path, "mac", NOW), 200)]
    assert any(t.startswith(" ● a") and "unknown" in t for t in texts)


def test_own_agent_with_stale_file_is_hung(tmp_path):
    daemon(tmp_path)
    path = write(tmp_path / "agents" / "mac" / "A.json", record("A"))
    os.utime(path, (NOW / 1000 - 20, NOW / 1000 - 20))

    (agent,) = status.load_snapshot(tmp_path, "mac", NOW).devices[0].agents

    assert agent.hung


def test_remote_devices_online_and_offline(tmp_path):
    daemon(tmp_path)
    write(tmp_path / "devices" / "zeta.json", {"device": "zeta", "alive": False, "last_beat_at": NOW - 600_000})
    write(tmp_path / "devices" / "linux.json", {"device": "linux", "alive": True, "last_beat_at": NOW - 1500})
    write(tmp_path / "agents" / "linux" / "L.json", record("L", "busy", cwd="/home/u/x"))
    # Files of an offline device are ignored even if still there.
    write(tmp_path / "agents" / "zeta" / "Z.json", record("Z"))

    snap = status.load_snapshot(tmp_path, "mac", NOW)

    _, linux, zeta = snap.devices
    assert (linux.name, linux.alive, linux.beat_age_ms, linux.last_beat_at) == ("linux", True, 1500, NOW - 1500)
    assert [(a.name, a.cwd) for a in linux.agents] == [("l", "~/x")]
    assert (zeta.alive, zeta.agents) == (False, [])


def test_daemon_states(tmp_path):
    assert status.load_snapshot(tmp_path, "mac", NOW).daemon == "not running"
    daemon(tmp_path, age_ms=8000)
    assert status.load_snapshot(tmp_path, "mac", NOW).daemon == "not running"
    daemon(tmp_path, connected=False)
    assert status.load_snapshot(tmp_path, "mac", NOW).daemon == "disconnected"


def test_unhealthy_daemon_is_red():
    (title,) = status.render(status.Snapshot("not running", []), 80)[:1]
    assert title == [("daemon status ", "title"), ("not running", "bad")]


def test_invalid_files_are_skipped(tmp_path):
    daemon(tmp_path)
    (tmp_path / "agents" / "mac").mkdir(parents=True)
    (tmp_path / "agents" / "mac" / "bad.json").write_text("{")
    write(tmp_path / "agents" / "mac" / "list.json", [1])
    write(tmp_path / "devices" / "Bad Name.json", {"alive": True})
    write(tmp_path / "devices" / "odd.json", "x")

    snap = status.load_snapshot(tmp_path, "mac", NOW)

    assert [d.name for d in snap.devices] == ["mac"]
    assert snap.devices[0].agents == []


def text_of(line):
    return "".join(text for text, _ in line)


def test_render_lines_fit_and_show_everything():
    snap = status.Snapshot(
        "healthy",
        [
            status.Device("mac", True, True, None, [
                status.Agent("nixconf", "busy", "~/nixconf", "nixconf:1", 125_000),
                status.Agent("old", "idle", "~", "", 5000, hung=True),
            ]),
            status.Device("linux", False, True, 2000, []),
            status.Device("pi", False, False, None, []),
        ],
    )

    lines = status.render(snap, 200, frame=3)
    texts = [text_of(line) for line in lines]

    assert lines[0] == [("daemon status ", "title"), ("healthy", "idle")]
    assert "mac · this device" in texts
    busy = lines[texts.index(" ◉ nixconf · nixconf:1 · busy  · 2m")]
    assert [style for _, style in busy] == ["busy", "name", "dim", "dim", "dim", "busy", "dim", "dim"]
    assert " ● old     ·           · hung? · 5s" in texts
    assert "linux  " in texts
    lit = [text_of(line) for line in status.render(snap, 200, lit=frozenset({"linux"}))]
    assert "linux ▪" in lit
    assert "   no agents" in texts
    assert "pi · offline" in texts

    for width in (10, 30):
        assert all(len(text_of(line)) <= width for line in status.render(snap, width))


def test_long_names_stay_within_width():
    agent = status.Agent("n" * 40, "waiting", "~", "t" * 40, 0)
    snap = status.Snapshot("healthy", [status.Device("mac", True, True, None, [agent])])

    assert all(len(text_of(line)) <= status.WIDTH for line in status.render(snap, 1000))


def test_busy_icon_animates_and_others_do_not():
    assert [status.icon("busy", f) for f in range(10)] == ["◌", "○", "⨀", "◉", "●", "◉", "⨀", "○", "◌", "◌"]
    assert {status.icon("idle", f) for f in range(10)} == {"●"}


def test_duration():
    assert [status.duration(ms) for ms in (None, 0, 59_999, 60_000, 7_200_000, 90_000_000)] == [
        "", "0s", "59s", "1m", "2h", "1d",
    ]


def test_beat_flash_lights_a_new_heartbeat_briefly():
    def snap(beat):
        return status.Snapshot("healthy", [status.Device("linux", False, True, 0, [], beat)])

    flash = status.BeatFlash()
    assert flash.update(snap(100), 10.0) == set()  # first sight
    assert flash.update(snap(100), 10.5) == set()  # same heartbeat
    assert flash.update(snap(200), 11.0) == {"linux"}
    assert flash.lit(11.0 + status.BEAT_FLASH_S - 0.01) == {"linux"}
    assert flash.lit(11.0 + status.BEAT_FLASH_S) == set()


def agents(*states):
    return [status.Agent(f"a{i}", state, "~", "", 0) for i, state in enumerate(states)]


def test_summary_counts_every_online_device_and_skips_zeros():
    snap = status.Snapshot("healthy", [
        status.Device("mac", True, True, None, agents("busy", "waiting", "busy")),
        status.Device("linux", False, True, 0, agents("unknown", "busy")),
    ])

    assert status.summary(snap) == (
        "#[fg=colour208]1 wait#[fg=default] · #[fg=yellow]3 busy#[fg=default] · #[fg=brightblack]1 unknown#[default]"
    )


def test_summary_without_agents_is_empty():
    assert status.summary(status.Snapshot("healthy", [status.Device("mac", True, True, None, [])])) == ""


def test_summary_without_daemon_counts_only_this_device():
    snap = status.Snapshot("not running", [
        status.Device("mac", True, True, None, agents("idle")),
        status.Device("linux", False, True, 0, agents("busy")),
    ])

    assert status.summary(snap) == "#[fg=green]1 idle#[default]"
