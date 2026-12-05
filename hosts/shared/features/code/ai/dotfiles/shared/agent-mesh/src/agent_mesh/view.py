"""The remote view: which other devices and agents are alive, per the protocol's Liveness rules.

Pure logic with no I/O. The caller validates each message (see `wire`) and feeds it to
`RemoteView` together with a monotonic clock; the mirror writer reads the changes through
`RemoteView.take_diff()` and the delivery code asks `is_device_alive` and `has_agent`.
"""

from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional

from .config import DEVICE_TIMEOUT_S, RECENT_RUNS


@dataclass(frozen=True)
class ViewDiff:
    """What changed in a `RemoteView` since the previous `take_diff()`.

    Changes are net: an agent added and removed in between does not appear, and
    one removed and added again with the same record does not either.

    devices: device -> whether it is alive now, for each device whose liveness changed.
    agents_added: records of agents that were not in the view before.
    agents_updated: new records of agents whose record changed.
    agents_removed: `(device, agent_id)` of agents that left the view.
    beaten: devices an accepted heartbeat arrived from (for the mirror's `last_beat_at`).
    """

    devices: dict[str, bool] = field(default_factory=dict)
    agents_added: list[dict] = field(default_factory=list)
    agents_updated: list[dict] = field(default_factory=list)
    agents_removed: list[tuple[str, str]] = field(default_factory=list)
    beaten: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (
            self.devices
            or self.agents_added
            or self.agents_updated
            or self.agents_removed
            or self.beaten
        )


@dataclass
class _Agent:
    record: dict
    content_seq: int
    join_seq: int


@dataclass
class _Device:
    run: Optional[str] = None
    recent_runs: deque = field(default_factory=deque)
    alive: bool = False
    last_beat_mono: float = 0.0
    last_beat_seq: Optional[int] = None
    # ("clean", seq) after a clean leave, ("will",) after a Will, None otherwise.
    left: Optional[tuple] = None
    agents: dict[str, _Agent] = field(default_factory=dict)
    # agent_id -> seq of the heartbeat or leave that removed it; blocks older records.
    tombstones: dict[str, int] = field(default_factory=dict)


class RemoteView:
    """Liveness of the other devices and their agents, judged from received messages.

    `own_device` is this daemon's device: every message about it is ignored. `clock`
    returns monotonic seconds. Every `apply` method takes an already validated message
    and returns nothing; read the effect through the queries and `take_diff()`.
    """

    def __init__(
        self,
        own_device: str,
        clock: Callable[[], float],
        timeout_s: float = DEVICE_TIMEOUT_S,
        recent_runs: int = RECENT_RUNS,
    ):
        self._own_device = own_device
        self._clock = clock
        self._timeout_s = timeout_s
        self._recent_runs = recent_runs
        self._devices: dict[str, _Device] = {}
        # Values at the first change since the last take_diff(), to report net changes.
        self._alive_baseline: dict[str, bool] = {}
        self._agent_baseline: dict[tuple[str, str], Optional[dict]] = {}
        self._beaten: set[str] = set()

    # Queries.

    def is_device_alive(self, device: str) -> bool:
        state = self._devices.get(device)
        return state is not None and state.alive

    def get_agent(self, device: str, agent: str) -> Optional[dict]:
        """The agent's latest record, or None if it is not in the view."""
        state = self._devices.get(device)
        entry = state.agents.get(agent) if state else None
        return entry.record if entry else None

    def has_agent(self, device: str, agent: str) -> bool:
        return self.get_agent(device, agent) is not None

    def agents(self, device: str) -> list[dict]:
        """Records of the device's agents in the view (none while it is not alive)."""
        state = self._devices.get(device)
        return [entry.record for entry in state.agents.values()] if state else []

    def alive_devices(self) -> list[str]:
        return sorted(name for name, state in self._devices.items() if state.alive)

    def take_diff(self) -> ViewDiff:
        """The net changes since the previous call, which this call then forgets."""
        devices = {
            device: self.is_device_alive(device)
            for device, before in self._alive_baseline.items()
            if self.is_device_alive(device) != before
        }
        added, updated, removed = [], [], []
        for (device, agent), before in self._agent_baseline.items():
            now = self.get_agent(device, agent)
            if before is None and now is not None:
                added.append(now)
            elif before is not None and now is None:
                removed.append((device, agent))
            elif before is not None and now != before:
                updated.append(now)
        diff = ViewDiff(
            devices=dict(sorted(devices.items())),
            agents_added=sorted(added, key=_record_key),
            agents_updated=sorted(updated, key=_record_key),
            agents_removed=sorted(removed),
            beaten=sorted(self._beaten),
        )
        self._alive_baseline.clear()
        self._agent_baseline.clear()
        self._beaten.clear()
        return diff

    # Received messages.

    def hello(self, device: str, run: str) -> None:
        """`hello/<device>`. A new run resets the device and makes it alive; the current run is a no-op.

        The current run's `hello` is ignored, including after a Will or a timeout: the
        heartbeat that follows a (re)connect revives the device.
        """
        if device == self._own_device:
            return
        state = self._devices.get(device)
        if state is not None and (run == state.run or run in state.recent_runs):
            return
        state = self._reset(device, run)
        self._set_alive(device, state, True)
        state.last_beat_mono = self._clock()

    def beat(self, device: str, run: str, seq: int, agents: list[dict]) -> None:
        """`beat/<device>`: the full list of the device's live agents decides who is there.

        Ignored when its run is an old one, when it is not newer than the last accepted
        heartbeat (a delayed QoS 0 beat), or when it does not exceed a clean leave's `seq`.
        """
        if device == self._own_device:
            return
        state = self._devices.get(device)
        if state is not None and run in state.recent_runs:
            return
        if state is None or run != state.run:
            state = self._reset(device, run)
        else:
            if state.last_beat_seq is not None and seq <= state.last_beat_seq:
                return
            if state.left is not None and state.left[0] == "clean" and seq <= state.left[1]:
                return
        state.left = None
        state.last_beat_seq = seq
        state.last_beat_mono = self._clock()
        self._set_alive(device, state, True)
        self._beaten.add(device)

        listed = {record["agent_id"] for record in agents}
        for agent in [a for a, entry in state.agents.items() if a not in listed]:
            if seq > state.agents[agent].join_seq:
                self._remove_agent(device, state, agent)
                state.tombstones[agent] = seq
        for record in agents:
            self._upsert_agent(device, state, record, seq, is_join=False)

    def device_leave(self, device: str, run: str, seq: Optional[int] = None) -> None:
        """`leave/<device>`. With `seq` it is a clean leave, without it the Will.

        Only the current run counts. A clean leave not newer than the last accepted
        heartbeat is stale and ignored.
        """
        if device == self._own_device:
            return
        state = self._devices.get(device)
        if state is None or run != state.run:
            return
        if seq is not None and state.last_beat_seq is not None and seq <= state.last_beat_seq:
            return
        state.left = ("clean", seq) if seq is not None else ("will",)
        self._set_alive(device, state, False)
        floor = seq if seq is not None else state.last_beat_seq
        self._drop_agents(device, state, floor)

    def join(self, device: str, run: str, seq: int, record: dict) -> None:
        """`join/<device>/<agent>`: adds the agent at once."""
        self._apply_agent_event(device, run, seq, record, is_join=True)

    def state(self, device: str, run: str, seq: int, record: dict) -> None:
        """`state/<device>/<agent>`: updates the agent; for an unknown agent it counts as a join."""
        self._apply_agent_event(device, run, seq, record, is_join=False)

    def agent_leave(self, device: str, agent: str, run: str, seq: int) -> None:
        """`leave/<device>/<agent>`: removes the agent at once and keeps a tombstone.

        Ignored for a run that is not current, and for a known agent whose record is newer.
        """
        if device == self._own_device:
            return
        state = self._devices.get(device)
        if state is None or run != state.run:
            return
        entry = state.agents.get(agent)
        if entry is not None:
            if seq < max(entry.content_seq, entry.join_seq):
                return
            self._remove_agent(device, state, agent)
        state.tombstones[agent] = max(state.tombstones.get(agent, seq), seq)

    # Own side.

    def tick(self) -> None:
        """Marks every alive device not alive that has had no heartbeat for the timeout."""
        now = self._clock()
        for device, state in self._devices.items():
            if state.alive and now - state.last_beat_mono > self._timeout_s:
                self._set_alive(device, state, False)
                self._drop_agents(device, state, state.last_beat_seq)

    def own_disconnect(self) -> None:
        """This daemon lost its connection: every remote device is not alive at once.

        Each device keeps its run and `seq` position, so its next heartbeat revives it.
        """
        for device, state in self._devices.items():
            if state.alive:
                self._set_alive(device, state, False)
                self._drop_agents(device, state, state.last_beat_seq)

    # Internals.

    def _apply_agent_event(
        self, device: str, run: str, seq: int, record: dict, is_join: bool
    ) -> None:
        if device == self._own_device:
            return
        state = self._devices.get(device)
        if state is None or run != state.run or not state.alive:
            return
        self._upsert_agent(device, state, record, seq, is_join)

    def _upsert_agent(
        self, device: str, state: _Device, record: dict, seq: int, is_join: bool
    ) -> None:
        agent = record["agent_id"]
        if state.tombstones.get(agent, -1) >= seq:
            return
        entry = state.agents.get(agent)
        if entry is None:
            self._touch_agent(device, agent)
            state.agents[agent] = _Agent(record, content_seq=seq, join_seq=seq)
            state.tombstones.pop(agent, None)
            return
        if is_join:
            entry.join_seq = max(entry.join_seq, seq)
        if seq > entry.content_seq:
            self._touch_agent(device, agent)
            entry.record = record
            entry.content_seq = seq

    def _reset(self, device: str, run: str) -> _Device:
        """Start the device over on a new run: remember the old one, drop everything else."""
        state = self._devices.get(device)
        if state is None:
            state = _Device(recent_runs=deque(maxlen=self._recent_runs))
            self._devices[device] = state
        else:
            for agent in list(state.agents):
                self._remove_agent(device, state, agent)
            if state.run is not None:
                state.recent_runs.append(state.run)
        state.tombstones.clear()
        state.run = run
        state.last_beat_seq = None
        state.left = None
        return state

    def _drop_agents(self, device: str, state: _Device, floor: Optional[int]) -> None:
        """Remove every agent, tombstoned so that a delayed record cannot bring it back."""
        for agent, entry in list(state.agents.items()):
            state.tombstones[agent] = max(
                state.tombstones.get(agent, -1),
                -1 if floor is None else floor,
                entry.content_seq,
                entry.join_seq,
            )
            self._remove_agent(device, state, agent)

    def _remove_agent(self, device: str, state: _Device, agent: str) -> None:
        self._touch_agent(device, agent)
        del state.agents[agent]

    def _set_alive(self, device: str, state: _Device, alive: bool) -> None:
        self._alive_baseline.setdefault(device, state.alive)
        state.alive = alive

    def _touch_agent(self, device: str, agent: str) -> None:
        self._agent_baseline.setdefault((device, agent), self.get_agent(device, agent))


def _record_key(record: dict) -> tuple[str, str]:
    return record["device"], record["agent_id"]


__all__ = ["RemoteView", "ViewDiff"]
