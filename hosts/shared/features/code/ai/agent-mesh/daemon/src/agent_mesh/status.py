"""`agent-mesh-status`: a read-only, full-screen view of the mesh, refreshed several times a second.

It reads only the local files (see PROTOCOL.md, Local files): this device's agent
records, the daemon's mirrors of the other devices, and `daemon.json`. It sends and
changes nothing. `q`, Esc or F11 quits, so the tmux key that opens it in a popup
also closes it.

`agent-mesh-status --tmux` prints one line of counts per state for the tmux status
bar instead, and exits.

`load_snapshot` and `render` are pure apart from reading files, for the tests; `main`
is the curses loop.
"""

import curses
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .config import AGENT_HANG_S, DEVICE_TIMEOUT_S, ConfigError, is_device_name, load_config
from .files import list_json, read_json

# Often enough that a heartbeat's flash shows soon after it arrives (one every 2 s).
REFRESH_S = 0.25
BEAT_FLASH_S = 0.3
# A state not in KNOWN_STATES (a newer client's) is shown as "unknown".
KNOWN_STATES = ("busy", "waiting", "idle")
STATES = KNOWN_STATES + ("unknown",)

# Shown as ~: the home directory on either device, which this one cannot know.
_HOME_RE = re.compile(r"^/(?:Users|home)/[^/]+(?=/|$)")


@dataclass(frozen=True)
class Agent:
    name: str
    state: str
    cwd: str
    tmux: str
    # Milliseconds since the record last changed (state, title or directory).
    age_ms: Optional[int]
    # Only for this device: the record file was not refreshed for AGENT_HANG_S.
    hung: bool = False


@dataclass(frozen=True)
class Device:
    name: str
    is_self: bool
    alive: bool
    # Milliseconds since its last heartbeat; None for this device or if unknown.
    beat_age_ms: Optional[int]
    agents: list[Agent] = field(default_factory=list)
    # The heartbeat's time as the daemon wrote it, to notice a new one; None if unknown.
    last_beat_at: Optional[int] = None


@dataclass(frozen=True)
class Snapshot:
    # "healthy" (running and connected to the broker), "disconnected" or "not running".
    daemon: str
    devices: list[Device]


def short_path(path: str) -> str:
    return _HOME_RE.sub("~", path)


def _tmux_label(record: dict) -> str:
    client = record.get("client_type")
    data = record.get("data")
    if client == "pi":
        mode = data.get("mode") if isinstance(data, dict) else None
        return f"pi:{mode}" if isinstance(mode, str) and mode else "pi"
    if client == "claude-code":
        return "claude"
    if not isinstance(data, dict):
        return ""
    tmux = data.get("tmux")
    if not isinstance(tmux, dict):
        return ""
    session, window = tmux.get("session"), tmux.get("window")
    if not isinstance(session, str) or not session:
        return ""
    return f"{session}:{window}" if isinstance(window, (str, int)) else session


def _agent(record: object, now_ms: int, mtime: Optional[float]) -> Optional[Agent]:
    if not isinstance(record, dict) or not isinstance(record.get("agent_id"), str):
        return None
    state = record.get("state")
    if not isinstance(state, str) or not state or state == "ended":
        # `ended` records wait for the daemon's cleanup; anything else is not valid.
        return None
    if state not in KNOWN_STATES:
        state = "unknown"
    name = record.get("name")
    cwd = record.get("cwd")
    updated = record.get("updated_at")
    return Agent(
        name=name if isinstance(name, str) and name else record["agent_id"],
        state=state,
        cwd=short_path(cwd) if isinstance(cwd, str) else "",
        tmux=_tmux_label(record),
        age_ms=max(0, now_ms - updated) if isinstance(updated, int) else None,
        hung=mtime is not None and now_ms / 1000 - mtime > AGENT_HANG_S,
    )


def _agents(directory: Path, now_ms: int, is_self: bool) -> list[Agent]:
    agents = []
    for path in list_json(directory):
        mtime = None
        if is_self:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
        agent = _agent(read_json(path), now_ms, mtime)
        if agent is not None:
            agents.append(agent)
    return sorted(agents, key=lambda a: (STATES.index(a.state), a.name))


def load_snapshot(root: Path, device: str, now_ms: int) -> Snapshot:
    """What the files under `root` say now, `device` being this one."""
    info = read_json(root / "daemon.json")
    updated = info.get("updated_at") if isinstance(info, dict) else None
    if not isinstance(updated, int) or now_ms - updated > DEVICE_TIMEOUT_S * 1000:
        daemon = "not running"
    else:
        daemon = "healthy" if info.get("connected") is True else "disconnected"

    devices = [Device(device, True, True, None, _agents(root / "agents" / device, now_ms, True))]
    others: dict[str, Device] = {}
    for path in list_json(root / "devices"):
        name = path.stem
        if name == device or not is_device_name(name):
            continue
        entry = read_json(path)
        if not isinstance(entry, dict):
            continue
        beat = entry.get("last_beat_at")
        alive = entry.get("alive") is True
        others[name] = Device(
            name,
            False,
            alive,
            max(0, now_ms - beat) if isinstance(beat, int) else None,
            _agents(root / "agents" / name, now_ms, False) if alive else [],
            beat if isinstance(beat, int) else None,
        )
    devices += [others[name] for name in sorted(others)]
    return Snapshot(daemon, devices)


def duration(ms: Optional[int]) -> str:
    if ms is None:
        return ""
    s = ms // 1000
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


# A rendered line: segments of (text, style), style being "title", "name", "dim",
# "hung", "beat", "bad", a state, or "" for plain text.
Line = list[tuple[str, str]]

# Per state: the icon frames (more than one is an animation) and the style.
ICONS = {
    "busy": ["◌", "○", "⨀", "◉", "●", "◉", "⨀", "○", "◌"],
    "waiting": ["●"],
    "idle": ["●"],
    "unknown": ["●"],
    "hung": ["●"],
}
FRAME_MS = 120
NAME_W = 24
TMUX_W = 18
# The widest line: icon, name, client/mode, state, and age columns separated by " · ".
WIDTH = 3 + NAME_W + 3 + TMUX_W + 3 + 7 + 3 + 3


def _fit(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def _clip(line: Line, width: int) -> Line:
    out: Line = []
    for text, style in line:
        if width <= 0:
            break
        if len(text) > width:
            text = _fit(text, width)
        out.append((text, style))
        width -= len(text)
    return out


def icon(state: str, frame: int) -> str:
    frames = ICONS[state]
    return frames[frame % len(frames)]


class BeatFlash:
    """Which devices' heartbeat dot is lit: for BEAT_FLASH_S after a new heartbeat.

    A device seen for the first time does not flash: its heartbeat is not new.
    """

    def __init__(self) -> None:
        self._last: dict[str, int] = {}
        self._until: dict[str, float] = {}

    def update(self, snapshot: Snapshot, now: float) -> set[str]:
        for device in snapshot.devices:
            beat = device.last_beat_at
            if beat is None:
                continue
            if device.name in self._last and beat != self._last[device.name]:
                self._until[device.name] = now + BEAT_FLASH_S
            self._last[device.name] = beat
        return self.lit(now)

    def lit(self, now: float) -> set[str]:
        return {name for name, until in self._until.items() if now < until}


def render(snapshot: Snapshot, width: int, frame: int = 0, lit: frozenset = frozenset()) -> list[Line]:
    """The screen as lines no wider than `width`.

    `frame` picks the animation frame; the devices in `lit` show their heartbeat dot.
    """
    health = "idle" if snapshot.daemon == "healthy" else "bad"
    lines: list[Line] = [[("daemon status ", "title"), (snapshot.daemon, health)]]
    agents = [a for d in snapshot.devices for a in d.agents]
    name_w = min(max([len(a.name) for a in agents] + [4]), NAME_W)
    tmux_w = min(max([len(a.tmux) for a in agents] + [0]), TMUX_W)
    state_w = max((len("hung?" if a.hung else a.state) for a in agents), default=0)

    for device in snapshot.devices:
        lines.append([])
        if device.is_self:
            lines.append([(device.name, "title"), (" · this device", "dim")])
        elif device.alive:
            # The dot's place stays blank between heartbeats, so nothing moves.
            lines.append([(device.name, "title"), (" ▪" if device.name in lit else "  ", "beat")])
        else:
            seen = f", last beat {duration(device.beat_age_ms)} ago" if device.beat_age_ms is not None else ""
            lines.append([(device.name, "dim"), (f" · offline{seen}", "dim")])
            continue
        if not device.agents:
            lines.append([("   no agents", "dim")])
        for agent in device.agents:
            style = "hung" if agent.hung else agent.state
            state_text = "hung?" if agent.hung else agent.state
            age = duration(agent.age_ms)
            row: Line = [
                (f" {icon(style, frame)} ", style),
                (f"{_fit(agent.name, name_w):<{name_w}}", "name"),
            ]
            if tmux_w > 0:
                row.append((" · ", "dim"))
                row.append((f"{_fit(agent.tmux, tmux_w):<{tmux_w}}", "dim"))
            row.append((" · ", "dim"))
            row.append((f"{state_text:<{state_w}}", style))
            if age:
                row.append((" · ", "dim"))
                row.append((age, "dim"))
            lines.append(row)
    return [_clip(line, width) for line in lines]


# The status bar's order and words, and each state's tmux colour.
# The colours match the curses ones in _styles: orange, yellow, green and grey.
SUMMARY = (("waiting", "wait", "colour208"), ("busy", "busy", "yellow"), ("idle", "idle", "green"),
           ("unknown", "unknown", "brightblack"))


def summary(snapshot: Snapshot) -> str:
    """The agents of every online device as tmux text, such as `1 wait · 2 idle`.

    States with no agents are left out, and so is everything when there are none.
    Without a running daemon, the other devices' mirrors may be stale, so only this
    device counts.
    """
    devices = [d for d in snapshot.devices if d.is_self or snapshot.daemon != "not running"]
    counts = {state: 0 for state in STATES}
    for device in devices:
        for agent in device.agents:
            counts[agent.state] += 1
    parts = [f"#[fg={color}]{counts[state]} {word}" for state, word, color in SUMMARY if counts[state]]
    return "#[fg=default] · ".join(parts) + ("#[default]" if parts else "")


def _styles() -> dict[str, int]:
    styles = {"": curses.A_NORMAL, "title": curses.A_BOLD}
    try:
        curses.start_color()
        curses.use_default_colors()
        # Orange and grey need 256 or 16 colours; with fewer, red and dim white stand in.
        orange = 208 if curses.COLORS >= 256 else curses.COLOR_RED
        grey = 8 if curses.COLORS >= 16 else curses.COLOR_WHITE
        colors = {"waiting": orange, "busy": curses.COLOR_YELLOW, "idle": curses.COLOR_GREEN,
                  "unknown": grey, "hung": curses.COLOR_MAGENTA, "name": curses.COLOR_WHITE,
                  "beat": curses.COLOR_GREEN, "bad": curses.COLOR_RED, "dim": -1}
        for i, (style, color) in enumerate(colors.items(), start=1):
            curses.init_pair(i, color, -1)
            styles[style] = curses.color_pair(i)
        if grey == curses.COLOR_WHITE:
            styles["unknown"] |= curses.A_DIM
    except curses.error:
        for style in ("waiting", "busy", "idle", "unknown", "hung", "name", "beat", "bad", "dim"):
            styles[style] = curses.A_NORMAL
    styles["dim"] |= curses.A_DIM
    return styles


def _loop(screen, root: Path, device: str) -> None:
    curses.curs_set(0)
    # Redraw every animation frame; read the files every REFRESH_S.
    screen.timeout(FRAME_MS)
    styles = _styles()
    flash = BeatFlash()
    snapshot, loaded = None, 0.0
    while True:
        now = time.time()
        if snapshot is None or now - loaded >= REFRESH_S:
            snapshot, loaded = load_snapshot(root, device, int(now * 1000)), now
            flash.update(snapshot, now)
        height, width = screen.getmaxyx()
        screen.erase()
        frame = int(now * 1000) // FRAME_MS
        for y, line in enumerate(render(snapshot, width - 1, frame, frozenset(flash.lit(now)))[:height]):
            x = 0
            for text, style in line:
                try:
                    screen.addstr(y, x, text, styles.get(style, curses.A_NORMAL))
                except curses.error:
                    # Wide characters can still run past the edge; the rest of the line is lost.
                    break
                x += len(text)
        screen.refresh()
        if screen.getch() in (ord("q"), 27, curses.KEY_F11):
            return


def main() -> int:
    try:
        cfg = load_config(os.environ)
    except ConfigError as error:
        print(f"agent-mesh-status: {error}", file=sys.stderr)
        return 2
    device = cfg.device
    root = cfg.directory
    if sys.argv[1:] == ["--tmux"]:
        text = summary(load_snapshot(root, device, int(time.time() * 1000)))
        # Padded only when there is something to show, so an empty mesh leaves no gap.
        print(f" {text} " if text else "")
        return 0
    # Esc must quit at once, not after curses' wait for an escape sequence.
    os.environ.setdefault("ESCDELAY", "25")
    try:
        curses.wrapper(_loop, root, device)
    except KeyboardInterrupt:
        pass
    return 0


__all__ = ["load_snapshot", "render", "summary", "icon", "Snapshot", "Device", "Agent", "WIDTH", "main"]
