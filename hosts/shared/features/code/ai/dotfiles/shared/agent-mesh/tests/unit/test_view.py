import pytest

from agent_mesh.config import DEVICE_TIMEOUT_S, RECENT_RUNS
from agent_mesh.view import RemoteView, ViewDiff

OWN = "macbook-air-m2"
DEV = "nixos-desktop-01"
OTHER = "router-01"
A1 = "01JDV1Z4R8C2B7K9M3N5P7Q1S3"
A2 = "01JDV1Y0A2B4C6D8E0F2G4H6J8"
R1 = "01JDW0A1B2C3D4E5F6G7H8J9K0"
R2 = "01JDW0A1B2C3D4E5F6G7H8J9K1"
R3 = "01JDW0A1B2C3D4E5F6G7H8J9K2"


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def rec(agent=A1, device=DEV, **overrides):
    base = {"v": 1, "agent_id": agent, "device": device, "state": "idle", "name": "n"}
    return {**base, **overrides}


# A step is applied to a view of DEV; see apply_step.
def apply_step(view, clock, step):
    name, *args = step
    if name == "t":
        clock.now += args[0]
    elif name == "hello":
        view.hello(DEV, *args)
    elif name == "beat":
        run, seq, agents = args
        view.beat(DEV, run, seq, agents)
    elif name == "leave":
        run, seq = args
        view.device_leave(DEV, run, seq)
    elif name == "join":
        run, seq, record = args
        view.join(DEV, run, seq, record)
    elif name == "state":
        run, seq, record = args
        view.state(DEV, run, seq, record)
    elif name == "aleave":
        agent, run, seq = args
        view.agent_leave(DEV, agent, run, seq)
    elif name == "tick":
        view.tick()
    elif name == "disc":
        view.own_disconnect()
    else:
        raise AssertionError(name)


def run_steps(steps):
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    for step in steps:
        apply_step(view, clock, step)
    return view


def present(view, device=DEV):
    return {record["agent_id"] for record in view.agents(device)}


# Each case: steps, expected alive, expected agent IDs.
SCENARIOS = {
    "unknown device is not alive": ([], False, set()),
    "hello makes the device alive": ([("hello", R1)], True, set()),
    "beat makes the device alive with its agents": (
        [("beat", R1, 1, [rec(A1), rec(A2)])],
        True,
        {A1, A2},
    ),
    # run
    "a beat of a new run drops the old run's agents": (
        [("beat", R1, 5, [rec(A1)]), ("beat", R2, 1, [rec(A2)])],
        True,
        {A2},
    ),
    "a hello of a new run drops the agents": (
        [("beat", R1, 5, [rec(A1)]), ("hello", R2)],
        True,
        set(),
    ),
    "a hello of the current run changes nothing": (
        [("beat", R1, 5, [rec(A1)]), ("hello", R1)],
        True,
        {A1},
    ),
    "a delayed beat of an old run is ignored": (
        [("beat", R1, 5, [rec(A1)]), ("beat", R2, 1, []), ("beat", R1, 6, [rec(A1)])],
        True,
        set(),
    ),
    "a delayed hello of an old run is ignored": (
        [("beat", R1, 5, [rec(A1)]), ("beat", R2, 1, []), ("hello", R1)],
        True,
        set(),
    ),
    "a beat of an old run cannot revive a timed out device": (
        [("beat", R1, 5, [rec(A1)]), ("beat", R2, 1, []), ("t", 8), ("tick",), ("beat", R1, 6, [rec(A1)])],
        False,
        set(),
    ),
    "a join of an old run is ignored": (
        [("beat", R1, 5, []), ("beat", R2, 1, []), ("join", R1, 9, rec(A1))],
        True,
        set(),
    ),
    "a join of a run not seen yet is ignored": (
        [("beat", R1, 5, []), ("join", R2, 1, rec(A1))],
        True,
        set(),
    ),
    "a state of an old run is ignored": (
        [("beat", R1, 5, [rec(A1)]), ("beat", R2, 1, [rec(A1, state="busy")]), ("state", R1, 9, rec(A1, state="waiting"))],
        True,
        {A1},
    ),
    "an agent leave of an old run is ignored": (
        [("beat", R1, 5, []), ("beat", R2, 1, [rec(A1)]), ("aleave", A1, R1, 9)],
        True,
        {A1},
    ),
    "a leave of an old run is ignored": (
        [("beat", R1, 5, []), ("beat", R2, 1, [rec(A1)]), ("leave", R1, 9)],
        True,
        {A1},
    ),
    # timeout
    "alive just within the timeout": (
        [("beat", R1, 1, [rec(A1)]), ("t", DEVICE_TIMEOUT_S), ("tick",)],
        True,
        {A1},
    ),
    "not alive after the timeout": (
        [("beat", R1, 1, [rec(A1)]), ("t", DEVICE_TIMEOUT_S + 0.1), ("tick",)],
        False,
        set(),
    ),
    "a beat restarts the timeout": (
        [("beat", R1, 1, [rec(A1)]), ("t", 5), ("beat", R1, 2, [rec(A1)]), ("t", 5), ("tick",)],
        True,
        {A1},
    ),
    "a hello alone times out too": (
        [("hello", R1), ("t", 8), ("tick",)],
        False,
        set(),
    ),
    "the same run revives after a timeout with a newer beat": (
        [("beat", R1, 1, [rec(A1)]), ("t", 8), ("tick",), ("beat", R1, 5, [rec(A2)])],
        True,
        {A2},
    ),
    "a delayed beat cannot revive after a timeout": (
        [("beat", R1, 4, [rec(A1)]), ("t", 8), ("tick",), ("beat", R1, 3, [rec(A1)])],
        False,
        set(),
    ),
    # clean leave and Will
    "a clean leave makes the device not alive": (
        [("beat", R1, 1, [rec(A1)]), ("leave", R1, 2)],
        False,
        set(),
    ),
    "a clean leave is not undone by an older beat": (
        [("beat", R1, 1, [rec(A1)]), ("leave", R1, 5), ("beat", R1, 3, [rec(A1)])],
        False,
        set(),
    ),
    "a clean leave is not undone by a beat with the same seq": (
        [("beat", R1, 1, [rec(A1)]), ("leave", R1, 5), ("beat", R1, 5, [rec(A1)])],
        False,
        set(),
    ),
    "a clean leave is undone by a newer beat": (
        [("beat", R1, 1, [rec(A1)]), ("leave", R1, 5), ("beat", R1, 6, [rec(A2)])],
        True,
        {A2},
    ),
    "a clean leave is undone by a new run": (
        [("beat", R1, 1, [rec(A1)]), ("leave", R1, 5), ("beat", R2, 1, [rec(A2)])],
        True,
        {A2},
    ),
    "a clean leave is not undone by a hello of its run": (
        [("beat", R1, 1, [rec(A1)]), ("leave", R1, 5), ("hello", R1)],
        False,
        set(),
    ),
    "a clean leave older than the last beat is stale": (
        [("beat", R1, 9, [rec(A1)]), ("leave", R1, 5)],
        True,
        {A1},
    ),
    "a Will makes the device not alive": (
        [("beat", R1, 1, [rec(A1)]), ("leave", R1, None)],
        False,
        set(),
    ),
    "a Will is corrected by the next beat": (
        [("beat", R1, 4, [rec(A1)]), ("leave", R1, None), ("beat", R1, 5, [rec(A1)])],
        True,
        {A1},
    ),
    "a Will is not undone by a delayed beat": (
        [("beat", R1, 4, [rec(A1)]), ("leave", R1, None), ("beat", R1, 3, [rec(A1)])],
        False,
        set(),
    ),
    "a Will of an old run is ignored": (
        [("beat", R1, 1, []), ("beat", R2, 1, [rec(A1)]), ("leave", R1, None)],
        True,
        {A1},
    ),
    "a leave of an unknown device is ignored": (
        [("leave", R1, None)],
        False,
        set(),
    ),
    # membership
    "a beat without an agent removes it": (
        [("beat", R1, 1, [rec(A1)]), ("beat", R1, 2, [])],
        True,
        set(),
    ),
    "a beat sent before the join cannot remove the agent": (
        [("beat", R1, 1, []), ("join", R1, 3, rec(A1)), ("beat", R1, 2, [])],
        True,
        {A1},
    ),
    "a beat sent after the join removes the agent": (
        [("beat", R1, 1, []), ("join", R1, 3, rec(A1)), ("beat", R1, 4, [])],
        True,
        set(),
    ),
    "a beat with the join's own seq cannot remove the agent": (
        [("beat", R1, 1, []), ("join", R1, 3, rec(A1)), ("beat", R1, 3, [])],
        True,
        {A1},
    ),
    "a delayed beat that lacks an agent is ignored": (
        [("beat", R1, 1, [rec(A1)]), ("beat", R1, 5, [rec(A1)]), ("beat", R1, 3, [])],
        True,
        {A1},
    ),
    "a join adds the agent at once": (
        [("beat", R1, 1, []), ("join", R1, 2, rec(A1))],
        True,
        {A1},
    ),
    "an agent leave removes it at once": (
        [("beat", R1, 1, [rec(A1), rec(A2)]), ("aleave", A1, R1, 2)],
        True,
        {A2},
    ),
    "a beat does not bring back a removed agent with an older seq": (
        [("beat", R1, 1, [rec(A1)]), ("aleave", A1, R1, 5), ("beat", R1, 4, [rec(A1)])],
        True,
        set(),
    ),
    # contents and tombstones
    "a state for an unknown agent counts as a join": (
        [("beat", R1, 1, []), ("state", R1, 2, rec(A1, state="busy"))],
        True,
        {A1},
    ),
    "a join for a device that is not alive is ignored": (
        [("beat", R1, 1, []), ("t", 8), ("tick",), ("join", R1, 2, rec(A1))],
        False,
        set(),
    ),
    "a state for a device that is not alive is ignored": (
        [("beat", R1, 1, []), ("leave", R1, 2), ("state", R1, 3, rec(A1))],
        False,
        set(),
    ),
    "a join for a device never seen is ignored": (
        [("join", R1, 2, rec(A1))],
        False,
        set(),
    ),
    "a join after an agent leave with a newer seq adds it again": (
        [("beat", R1, 1, [rec(A1)]), ("aleave", A1, R1, 2), ("join", R1, 3, rec(A1))],
        True,
        {A1},
    ),
    "a delayed join cannot bring back an agent that left": (
        [("beat", R1, 1, []), ("aleave", A1, R1, 3), ("join", R1, 2, rec(A1))],
        True,
        set(),
    ),
    "a leave before its join (reordered) keeps the agent out": (
        [("beat", R1, 1, []), ("aleave", A1, R1, 3), ("state", R1, 2, rec(A1))],
        True,
        set(),
    ),
    "a delayed leave cannot remove a newer record": (
        [("beat", R1, 1, []), ("join", R1, 5, rec(A1)), ("aleave", A1, R1, 3)],
        True,
        {A1},
    ),
    "a delayed state cannot bring back an agent a later beat removed": (
        [("beat", R1, 1, [rec(A1)]), ("beat", R1, 5, []), ("state", R1, 4, rec(A1))],
        True,
        set(),
    ),
    "a delayed join cannot bring back an agent after a device timeout": (
        [("beat", R1, 1, []), ("join", R1, 3, rec(A1)), ("t", 8), ("tick",), ("beat", R1, 6, []), ("join", R1, 3, rec(A1))],
        True,
        set(),
    ),
    # own disconnect
    "own disconnect makes the device not alive": (
        [("beat", R1, 1, [rec(A1)]), ("disc",)],
        False,
        set(),
    ),
    "a beat after own disconnect revives the device": (
        [("beat", R1, 1, [rec(A1)]), ("disc",), ("beat", R1, 2, [rec(A1)])],
        True,
        {A1},
    ),
}


@pytest.mark.parametrize("steps,alive,agents", SCENARIOS.values(), ids=SCENARIOS.keys())
def test_scenarios(steps, alive, agents):
    view = run_steps(steps)
    assert view.is_device_alive(DEV) is alive
    assert present(view) == agents
    for agent in agents:
        assert view.has_agent(DEV, agent)


def test_newest_record_wins_by_seq():
    cases = [
        # (steps, expected state of A1)
        ([("beat", R1, 1, [rec(A1, state="idle")]), ("state", R1, 2, rec(A1, state="busy"))], "busy"),
        ([("beat", R1, 1, []), ("state", R1, 5, rec(A1, state="busy")), ("state", R1, 4, rec(A1, state="idle"))], "busy"),
        ([("beat", R1, 1, []), ("state", R1, 5, rec(A1, state="busy")), ("beat", R1, 4, [rec(A1, state="idle")])], "busy"),
        ([("beat", R1, 1, []), ("state", R1, 3, rec(A1, state="busy")), ("beat", R1, 4, [rec(A1, state="waiting")])], "waiting"),
        ([("beat", R1, 1, [rec(A1, state="idle")]), ("join", R1, 3, rec(A1, state="waiting"))], "waiting"),
    ]
    for steps, expected in cases:
        assert run_steps(steps).get_agent(DEV, A1)["state"] == expected, steps


def test_get_agent_of_unknown_is_none():
    view = run_steps([("beat", R1, 1, [rec(A1)])])
    assert view.get_agent(DEV, A2) is None
    assert view.get_agent(OTHER, A1) is None
    assert not view.has_agent(OTHER, A1)


def test_agents_are_per_device():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    view.beat(DEV, R1, 1, [rec(A1)])
    view.beat(OTHER, R1, 1, [rec(A2, device=OTHER)])
    assert present(view, DEV) == {A1}
    assert present(view, OTHER) == {A2}
    assert view.alive_devices() == sorted([DEV, OTHER])
    view.device_leave(OTHER, R1, 2)
    assert view.alive_devices() == [DEV]
    assert view.is_device_alive(DEV)


def test_devices_time_out_independently():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    view.beat(DEV, R1, 1, [])
    clock.now += 5
    view.beat(OTHER, R1, 1, [])
    clock.now += 3
    view.tick()
    assert not view.is_device_alive(DEV)
    assert view.is_device_alive(OTHER)


def test_own_disconnect_affects_every_device_at_once():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    view.beat(DEV, R1, 1, [rec(A1)])
    view.beat(OTHER, R1, 1, [rec(A2, device=OTHER)])
    view.own_disconnect()
    assert view.alive_devices() == []
    assert not view.has_agent(DEV, A1) and not view.has_agent(OTHER, A2)


def test_messages_about_own_device_are_ignored():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    own = rec(A1, device=OWN)
    view.hello(OWN, R1)
    view.beat(OWN, R1, 1, [own])
    view.join(OWN, R1, 2, own)
    view.state(OWN, R1, 3, own)
    view.agent_leave(OWN, A1, R1, 4)
    view.device_leave(OWN, R1, 5)
    assert not view.is_device_alive(OWN)
    assert not view.has_agent(OWN, A1)
    assert view.take_diff().is_empty


def test_only_the_last_recent_runs_are_remembered():
    runs = [f"01JDW0A1B2C3D4E5F6G7H8J9{i:02d}"[:26] for i in range(RECENT_RUNS + 3)]
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    for run in runs:
        view.beat(DEV, run, 1, [])
    # The newest RECENT_RUNS old runs are still refused...
    view.beat(DEV, runs[-2], 9, [rec(A1)])
    assert not view.has_agent(DEV, A1)
    # ...but one that fell out of memory counts as a new run.
    view.beat(DEV, runs[0], 9, [rec(A1)])
    assert view.has_agent(DEV, A1)


# Diffs.


def diff_of(steps):
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    for step in steps:
        apply_step(view, clock, step)
    return view.take_diff()


def test_empty_diff_for_a_fresh_view():
    assert RemoteView(OWN, FakeClock()).take_diff() == ViewDiff()


def test_first_beat_diff():
    diff = diff_of([("beat", R1, 1, [rec(A2), rec(A1)])])
    assert diff.devices == {DEV: True}
    assert diff.agents_added == sorted([rec(A1), rec(A2)], key=lambda r: r["agent_id"])
    assert diff.agents_updated == [] and diff.agents_removed == []
    assert diff.beaten == [DEV]


def test_diff_is_taken_once():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    view.beat(DEV, R1, 1, [rec(A1)])
    assert not view.take_diff().is_empty
    assert view.take_diff().is_empty


def test_later_diffs_report_only_new_changes():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    view.beat(DEV, R1, 1, [rec(A1), rec(A2)])
    view.take_diff()

    view.beat(DEV, R1, 2, [rec(A1, state="busy")])
    diff = view.take_diff()
    assert diff.devices == {}
    assert diff.agents_added == []
    assert diff.agents_updated == [rec(A1, state="busy")]
    assert diff.agents_removed == [(DEV, A2)]
    assert diff.beaten == [DEV]

    view.beat(DEV, R1, 3, [rec(A1, state="busy")])
    diff = view.take_diff()
    assert diff.agents_updated == [] and diff.agents_removed == []
    assert diff.beaten == [DEV]


def test_diff_is_net():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    view.beat(DEV, R1, 1, [rec(A1)])
    view.take_diff()

    # Added and removed again between two takes: nothing to report.
    view.join(DEV, R1, 2, rec(A2))
    view.agent_leave(DEV, A2, R1, 3)
    # Changed and changed back: nothing either.
    view.state(DEV, R1, 4, rec(A1, state="busy"))
    view.state(DEV, R1, 5, rec(A1))
    assert view.take_diff().is_empty


def test_diff_reports_device_going_away_and_coming_back():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    view.beat(DEV, R1, 1, [rec(A1)])
    view.take_diff()

    clock.now += 8
    view.tick()
    diff = view.take_diff()
    assert diff.devices == {DEV: False}
    assert diff.agents_removed == [(DEV, A1)]

    view.beat(DEV, R1, 2, [rec(A1)])
    diff = view.take_diff()
    assert diff.devices == {DEV: True}
    assert diff.agents_added == [rec(A1)]

    view.own_disconnect()
    diff = view.take_diff()
    assert diff.devices == {DEV: False}
    assert diff.agents_removed == [(DEV, A1)]


def test_diff_for_run_reset_removes_old_agents_and_keeps_device_alive():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    view.beat(DEV, R1, 1, [rec(A1)])
    view.take_diff()
    view.hello(DEV, R2)
    diff = view.take_diff()
    assert diff.devices == {}
    assert diff.agents_removed == [(DEV, A1)]
    assert diff.beaten == []


def test_ignored_messages_leave_no_diff():
    clock = FakeClock()
    view = RemoteView(OWN, clock)
    view.beat(DEV, R1, 5, [rec(A1)])
    view.take_diff()
    view.beat(DEV, R1, 4, [])
    view.hello(DEV, R1)
    view.join(DEV, R2, 9, rec(A2))
    assert view.take_diff().is_empty
