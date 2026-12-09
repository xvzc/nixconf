"""This device's agents: which are alive, hung, ended or gone, and what to publish when their files change."""

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from .config import AGENT_HANG_S, is_ulid
from .files import list_json, read_json
from .proc import ProcessStatus, check_process
from .wire import WireError, validate_agent_record

log = logging.getLogger(__name__)

LIVE = "live"
HUNG = "hung"


@dataclass(frozen=True)
class AgentFile:
    """One record file as read: its name without `.json`, its modification time, its parsed content or None."""

    stem: str
    mtime_ns: int
    content: Any


@dataclass(frozen=True)
class Join:
    """Publish `join/<device>/<agent>`: the agent started or came back from a hang."""

    record: dict


@dataclass(frozen=True)
class State:
    """Publish `state/<device>/<agent>`: the record's content changed."""

    record: dict


@dataclass(frozen=True)
class Leave:
    """The agent ended, crashed or vanished: publish `leave/<device>/<agent>` if `announced`.

    Always remove its record, `inbox/` and `outbox/`.
    """

    agent_id: str
    reason: str  # "ended", "gone" or "removed"
    announced: bool  # whether its `join` was published, so others know it


Event = Join | State | Leave


class FileSource(Protocol):
    def __call__(self) -> list[AgentFile]: ...


class DirectorySource:
    """Reads `*.json` files of one directory; `.tmp-*` files are skipped, unparseable ones have content None."""

    def __init__(self, directory: Path, reader: Callable[[Path], Any] = read_json):
        self._directory = Path(directory)
        self._reader = reader

    def __call__(self) -> list[AgentFile]:
        result = []
        for path in list_json(self._directory):
            try:
                mtime_ns = path.stat().st_mtime_ns
            except OSError:
                continue
            result.append(AgentFile(path.stem, mtime_ns, self._reader(path)))
        return result


@dataclass
class _Agent:
    record: dict
    published: Optional[str]  # canonical JSON last published; None if the agent was never announced
    mtime_ns: int
    last_change: float  # monotonic time at which the daemon last saw `mtime_ns` change
    identity: Optional[float] = None
    status: str = LIVE


def _canonical(record: dict) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


class LocalAgents:
    """Judges this device's agents from their record files on each `scan()`."""

    def __init__(
        self,
        device: str,
        source: FileSource,
        clock: Callable[[], float],
        process_checker: Callable[[int, float, Optional[float]], ProcessStatus] = check_process,
    ):
        self._device = device
        self._source = source
        self._clock = clock
        self._check_process = process_checker
        self._agents: dict[str, _Agent] = {}
        # stem -> mtime of the invalid content already logged, so a file is logged once per change.
        self._invalid_logged: dict[str, int] = {}

    def scan(self) -> list[Event]:
        """Read the files once and return what to publish and clean up, in agent ID order."""
        now = self._clock()
        events: list[Event] = []
        seen = set()
        for agent_file in sorted(self._source(), key=lambda item: item.stem):
            if not is_ulid(agent_file.stem):
                continue
            seen.add(agent_file.stem)
            event = self._scan_file(agent_file, now)
            if event is not None:
                events.append(event)
        for agent_id in sorted(set(self._agents) - seen):
            agent = self._agents.pop(agent_id)
            events.append(Leave(agent_id, "removed", agent.published is not None))
        self._invalid_logged = {
            stem: mtime for stem, mtime in self._invalid_logged.items() if stem in seen
        }
        return events

    def alive_records(self) -> list[dict]:
        """The full records of the live agents (not hung), in agent ID order, for the heartbeat."""
        return [agent.record for _, agent in sorted(self._agents.items()) if agent.status == LIVE]

    def known_ids(self) -> list[str]:
        """The IDs of every tracked agent, hung ones included, in ID order: their files are still in use."""
        return sorted(self._agents)

    def is_alive(self, agent_id: str) -> bool:
        """Whether a same-device message target is alive, by the daemon's local checks."""
        agent = self._agents.get(agent_id)
        return agent is not None and agent.status == LIVE

    def _valid_record(self, agent_file: AgentFile) -> Optional[dict]:
        if agent_file.content is None:
            return None
        try:
            record = validate_agent_record(agent_file.content, allow_ended=True)
            if record["agent_id"] != agent_file.stem or record["device"] != self._device:
                raise WireError("agent_id or device does not match")
        except WireError as error:
            if self._invalid_logged.get(agent_file.stem) != agent_file.mtime_ns:
                self._invalid_logged[agent_file.stem] = agent_file.mtime_ns
                log.warning("ignoring invalid record %s.json: %s", agent_file.stem, error)
            return None
        return record

    def _scan_file(self, agent_file: AgentFile, now: float) -> Optional[Event]:
        agent_id = agent_file.stem
        agent = self._agents.get(agent_id)
        if agent is not None and agent.mtime_ns != agent_file.mtime_ns:
            agent.mtime_ns = agent_file.mtime_ns
            agent.last_change = now

        # An unparseable or invalid file is read again on the next scan. A tracked agent keeps its last
        # valid record meanwhile, so its crash and hang checks go on.
        record = self._valid_record(agent_file)
        if record is None:
            if agent is None:
                return None
            record = agent.record
        elif agent is None:
            agent = self._agents[agent_id] = _Agent(record, None, agent_file.mtime_ns, now)
        elif (agent.record["pid"], agent.record["started_at"]) != (record["pid"], record["started_at"]):
            agent.identity = None
        agent.record = record

        if record["state"] == "ended":
            return self._leave(agent_id, "ended")
        status = self._check_process(record["pid"], record["started_at"], agent.identity)
        agent.identity = status.identity
        if status.gone:
            return self._leave(agent_id, "gone")

        if now - agent.last_change > AGENT_HANG_S:
            agent.status = HUNG
            return None
        # A hung agent that refreshed its file rejoins, even if its content is unchanged.
        if agent.published is None or agent.status == HUNG:
            agent.status = LIVE
            agent.published = _canonical(record)
            return Join(record)
        if _canonical(record) != agent.published:
            agent.published = _canonical(record)
            return State(record)
        return None

    def _leave(self, agent_id: str, reason: str) -> Leave:
        agent = self._agents.pop(agent_id)
        return Leave(agent_id, reason, agent.published is not None)
