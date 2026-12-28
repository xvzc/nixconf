"""The local files agents read: other devices' mirrors, inbox writes and cleanup.

The daemon is the only writer of everything here except this device's own
`agents/<device>/`, which belongs to the agents and is never touched.
"""

import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from .config import INBOX_TTL_S, is_device_name, is_ulid
from .files import TMP_PREFIX, atomic_write, list_json
from .ulid import MonotonicUlid
from .wire import validate_agent_record

CURSOR_NAME = ".cursor"
ORPHAN_GRACE_S = 60
# Directories of the earlier draft's layout, removed at start.
LEGACY_DIRECTORIES = ("sessions", "hosts")


@dataclass(frozen=True)
class DeviceChange:
    """Another device became alive or not alive (`last_beat_at` in epoch ms, this device's clock)."""

    device: str
    alive: bool
    last_beat_at: int


@dataclass(frozen=True)
class AgentRef:
    device: str
    agent_id: str


@dataclass(frozen=True)
class ViewDiff:
    """What changed in the view of other devices since the last diff."""

    devices: tuple[DeviceChange, ...] = ()
    agents_upserted: tuple[dict, ...] = ()  # full validated records, wire shape
    agents_removed: tuple[AgentRef, ...] = ()


def _remove_path(path: Path) -> None:
    """Delete a file, symlink or directory tree; a symlink is removed, never followed."""
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


class Mirror:
    def __init__(
        self,
        directory: Path,
        device: str,
        ulid: Optional[MonotonicUlid] = None,
        wall_clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not is_device_name(device):
            raise ValueError(f"not a device name: {device!r}")
        self._root = Path(directory)
        self._device = device
        self._ulid = ulid or MonotonicUlid()
        self._wall_clock = wall_clock
        self._monotonic = monotonic
        self._orphan_since: dict[Path, float] = {}

    # Paths are built only from names checked here, so none can leave the root.

    def _remote_device(self, name: object) -> str:
        if not is_device_name(name):
            raise ValueError(f"not a device name: {name!r}")
        if name == self._device:
            raise ValueError("the mirror does not manage this device's own files")
        return name

    @staticmethod
    def _agent_id(value: object) -> str:
        if not is_ulid(value):
            raise ValueError(f"not an agent ID: {value!r}")
        return value

    def _agents_dir(self, device: str) -> Path:
        return self._root / "agents" / self._remote_device(device)

    def _inbox_dir(self, agent_id: str) -> Path:
        return self._root / "inbox" / self._agent_id(agent_id)

    def _outbox_dir(self, agent_id: str) -> Path:
        return self._root / "outbox" / self._agent_id(agent_id)

    # Start

    def start(self) -> None:
        """Empty the view: delete other devices' files and the earlier draft's directories."""
        agents = self._root / "agents"
        if agents.is_dir():
            for entry in agents.iterdir():
                if entry.name != self._device:
                    _remove_path(entry)
        devices = self._root / "devices"
        if devices.is_dir():
            for entry in devices.iterdir():
                _remove_path(entry)
        for name in LEGACY_DIRECTORIES:
            _remove_path(self._root / name)

    # Mirrors of other devices

    def apply(self, diff: ViewDiff) -> None:
        for change in diff.devices:
            self._apply_device(change)
        for record in diff.agents_upserted:
            self._upsert_agent(record)
        for ref in diff.agents_removed:
            path = self._agents_dir(ref.device) / f"{self._agent_id(ref.agent_id)}.json"
            path.unlink(missing_ok=True)

    def _apply_device(self, change: DeviceChange) -> None:
        device = self._remote_device(change.device)
        payload = {"device": device, "alive": change.alive, "last_beat_at": change.last_beat_at}
        atomic_write(self._root / "devices" / f"{device}.json", json.dumps(payload))
        if not change.alive:
            _remove_path(self._agents_dir(device))

    def _upsert_agent(self, record: dict) -> None:
        validate_agent_record(record)
        path = self._agents_dir(record["device"]) / f"{self._agent_id(record['agent_id'])}.json"
        atomic_write(path, json.dumps(record))

    # Inbox

    def write_inbox(self, agent_id: str, message: dict) -> str:
        """Write a message to an agent's inbox and return its key.

        The key is greater than the agent's `.cursor` and every key in its inbox.
        """
        inbox = self._inbox_dir(agent_id)
        floor = self._inbox_floor(inbox)
        key = self._ulid.next(floor)
        atomic_write(inbox / f"{key}.json", json.dumps(message))
        return key

    @staticmethod
    def _read_cursor(inbox: Path) -> Optional[str]:
        try:
            text = (inbox / CURSOR_NAME).read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return text if is_ulid(text) else None

    def _inbox_floor(self, inbox: Path) -> Optional[str]:
        keys = [path.stem for path in list_json(inbox) if is_ulid(path.stem)]
        cursor = self._read_cursor(inbox)
        if cursor is not None:
            keys.append(cursor)
        # ULIDs compare as text in the same order as their values.
        return max(keys, default=None)

    # Cleanup

    def end_agent(self, agent_id: str) -> None:
        """Delete an ended agent's `inbox/` and `outbox/`."""
        _remove_path(self._inbox_dir(agent_id))
        _remove_path(self._outbox_dir(agent_id))

    def cleanup(self, known_agents: Iterable[str]) -> None:
        """Delete handled and expired inbox files, and the directories of agents that are gone.

        `known_agents` are the IDs of this device's agents. A directory of any other
        name goes after it has stayed orphaned for `ORPHAN_GRACE_S`.
        """
        known = set(known_agents)
        for name in sorted(known):
            self._clean_inbox(self._inbox_dir(name))
        self._remove_stale_tmp_files(self._root / "agents" / self._device)
        self._remove_stale_tmp_files(self._root / "clients" / "claude-code")
        self._remove_stale_tmp_files(self._root / "clients" / "pi")
        outbox = self._root / "outbox"
        if outbox.is_dir():
            for entry in outbox.iterdir():
                if entry.is_dir() and not entry.is_symlink():
                    self._remove_stale_tmp_files(entry)
        now = self._monotonic()
        seen: set[Path] = set()
        for parent in ("inbox", "outbox"):
            base = self._root / parent
            if not base.is_dir():
                continue
            for entry in base.iterdir():
                if entry.name in known or not (entry.is_dir() or entry.is_symlink()):
                    continue
                # An agent whose record file stopped validating is not tracked, but it is not gone.
                if (self._root / "agents" / self._device / f"{entry.name}.json").exists():
                    continue
                seen.add(entry)
                first_seen = self._orphan_since.setdefault(entry, now)
                if now - first_seen >= ORPHAN_GRACE_S:
                    _remove_path(entry)
                    seen.discard(entry)
        # An agent that came back, or a directory already gone, is no longer an orphan.
        self._orphan_since = {path: self._orphan_since[path] for path in seen}

    def _clean_inbox(self, inbox: Path) -> None:
        cursor = self._read_cursor(inbox)
        now = self._wall_clock()
        for path in list_json(inbox):
            expired = False
            try:
                expired = now - path.stat().st_mtime >= INBOX_TTL_S
            except FileNotFoundError:
                continue
            handled = cursor is not None and path.stem <= cursor
            if handled or expired:
                path.unlink(missing_ok=True)
        self._remove_stale_tmp_files(inbox)

    def _remove_stale_tmp_files(self, directory: Path) -> None:
        """A crashed write leaves a `.tmp-*` file that no reader uses; remove those older than the grace."""
        now = self._wall_clock()
        try:
            leftovers = [p for p in directory.iterdir() if p.name.startswith(TMP_PREFIX)]
        except (FileNotFoundError, NotADirectoryError):
            return
        for path in leftovers:
            try:
                if path.is_file() and now - path.stat().st_mtime >= ORPHAN_GRACE_S:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
