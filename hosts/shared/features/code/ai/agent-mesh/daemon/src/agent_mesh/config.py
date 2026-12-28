"""Protocol constants and JSON config parsing: the contract every module shares."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

ROOT = "agent-mesh/v1"
PROTOCOL_VERSION = 1

BEAT_S = 2
DEVICE_TIMEOUT_S = 7
AGENT_HANG_S = 15
OUTBOX_MAX_AGE_S = 5
DEDUPE_TTL_S = 86400
RATE_WINDOW_S = 60
RATE_MAX = 10
MAX_MSG_BYTES = 65536
INBOX_TTL_S = 86400
POLL_S = 0.25
RECENT_RUNS = 8

CONNECT_TIMEOUT_S = 2.0
MSG_CONNECT_TIMEOUT_S = 5.0
MSG_READ_TIMEOUT_S = 10.0
PEER_BACKOFF_S = (1.0, 2.0, 4.0, 5.0)
STOP_WAIT_S = 2.0

DEFAULT_PORT = 7788
DEFAULT_BIND = "0.0.0.0"
DEFAULT_LOG_LEVEL = "INFO"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

# Names that become path components are checked against these before use.
DEVICE_RE = re.compile(r"^[a-z0-9-]+$")
ULID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


class ConfigError(ValueError):
    """The configuration file does not describe a valid daemon configuration."""


@dataclass(frozen=True)
class Peer:
    device: str
    host: str
    port: int


@dataclass(frozen=True)
class Config:
    device: str
    bind: str
    port: int
    peers: tuple[Peer, ...]
    directory: Path
    log_level: str


def is_device_name(value: object) -> bool:
    # fullmatch semantics: "$" alone would accept a trailing newline.
    return isinstance(value, str) and DEVICE_RE.fullmatch(value) is not None


def is_ulid(value: object) -> bool:
    return isinstance(value, str) and ULID_RE.fullmatch(value) is not None


def resolve_config_path(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the config.json path from AGENT_MESH_CONFIG, XDG_CONFIG_HOME, or ~/.config."""
    source = os.environ if env is None else env
    explicit = source.get("AGENT_MESH_CONFIG", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    xdg = source.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "agent-mesh" / "config.json"
    return Path("~/.config/agent-mesh/config.json").expanduser()


def _parse_port_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{label} {value!r} must be an integer")
    if not 1 <= value <= 65535:
        raise ConfigError(f"{label} {value} is out of range 1-65535")
    return value


def _parse_http_target(url: str, default_port: int, raw_entry: object) -> tuple[str, int]:
    if not isinstance(url, str) or not url.startswith("http://"):
        raise ConfigError(f"peers entry {raw_entry!r} must use http:// scheme")
    parsed = urlsplit(url)
    if parsed.scheme != "http":
        raise ConfigError(f"peers entry {raw_entry!r} must use http:// scheme")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ConfigError(f"peers entry {raw_entry!r} must not contain path, query, or userinfo")
    netloc = parsed.netloc
    if not netloc:
        raise ConfigError(f"peers entry {raw_entry!r} has no host")
    try:
        parsed_port = parsed.port
    except ValueError:
        raise ConfigError(f"peers entry {raw_entry!r} has an invalid port") from None
    if parsed_port is None:
        if netloc.endswith(":") and not netloc.endswith("]"):
            raise ConfigError(f"peers entry {raw_entry!r} has an invalid port")
        port = default_port
    else:
        if not 1 <= parsed_port <= 65535:
            raise ConfigError(f"peers entry {raw_entry!r} port {parsed_port} is out of range 1-65535")
        port = parsed_port
    if netloc.startswith("["):
        host, _, _ = netloc[1:].partition("]")
    else:
        host = netloc.rsplit(":", 1)[0] if parsed_port is not None else netloc
    if not host:
        raise ConfigError(f"peers entry {raw_entry!r} has no host")
    return host, port


def _parse_peer(entry: Any, default_port: int) -> Peer:
    if isinstance(entry, dict):
        peer_device = entry.get("device")
        if not is_device_name(peer_device):
            raise ConfigError(
                f"peers device {peer_device!r} must contain only lowercase letters, digits and '-'"
            )
        url = entry.get("url")
        if not isinstance(url, str):
            raise ConfigError(f"peers entry {entry!r} must have a string 'url'")
        host, port = _parse_http_target(url.strip(), default_port, entry)
        return Peer(peer_device, host, port)

    if isinstance(entry, str):
        text = entry.strip()
        if not text:
            raise ConfigError("peers entry must not be empty")
        if "=" in text:
            peer_device, _, url = text.partition("=")
            peer_device = peer_device.strip()
            if not is_device_name(peer_device):
                raise ConfigError(
                    f"peers device {peer_device!r} must contain only lowercase letters, digits and '-'"
                )
            host, port = _parse_http_target(url.strip(), default_port, text)
            return Peer(peer_device, host, port)
        url = text if "://" in text else f"http://{text}"
        host, port = _parse_http_target(url, default_port, text)
        peer_device = host.split(".", 1)[0]
        if not is_device_name(peer_device):
            raise ConfigError(f"peers derived device {peer_device!r} from {text!r} is invalid")
        return Peer(peer_device, host, port)

    raise ConfigError(f"peers entry {entry!r} must be an object or string")


def _parse_peers(raw_peers: Any, own_device: str, default_port: int) -> tuple[Peer, ...]:
    if raw_peers is None:
        return ()
    if not isinstance(raw_peers, list):
        raise ConfigError("peers must be a JSON array")
    peers: list[Peer] = []
    seen: set[str] = set()
    for entry in raw_peers:
        peer = _parse_peer(entry, default_port)
        if peer.device == own_device:
            continue
        if peer.device in seen:
            raise ConfigError(f"duplicate peer device {peer.device!r} in peers")
        seen.add(peer.device)
        peers.append(peer)
    return tuple(peers)


def load_config_dict(raw: Any) -> Config:
    """Validate a parsed JSON object into a Config; raise ConfigError."""
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a JSON object")

    device = raw.get("device")
    if not device:
        raise ConfigError("device is required")
    if not is_device_name(device):
        raise ConfigError(
            f"device {device!r} must contain only lowercase letters, digits and '-'"
        )

    raw_bind = raw.get("bind")
    if raw_bind is None:
        bind = DEFAULT_BIND
    elif isinstance(raw_bind, str) and raw_bind.strip():
        bind = raw_bind.strip()
    else:
        raise ConfigError(f"bind {raw_bind!r} must be a non-empty string")

    raw_port = raw.get("port")
    port = DEFAULT_PORT if raw_port is None else _parse_port_int(raw_port, "port")

    peers = _parse_peers(raw.get("peers"), device, port)

    raw_dir = raw.get("dir")
    if raw_dir is None or raw_dir == "":
        directory = Path("~/.cache/agent-mesh").expanduser()
    elif isinstance(raw_dir, str):
        directory = Path(raw_dir).expanduser()
    else:
        raise ConfigError(f"dir {raw_dir!r} must be a string")

    raw_log = raw.get("log_level")
    if raw_log is None or raw_log == "":
        log_level = DEFAULT_LOG_LEVEL
    elif isinstance(raw_log, str):
        log_level = raw_log.upper()
    else:
        raise ConfigError(f"log_level {raw_log!r} must be a string")
    if log_level not in LOG_LEVELS:
        raise ConfigError(
            f"log_level {log_level!r} must be one of {', '.join(LOG_LEVELS)}"
        )

    return Config(device, bind, port, peers, directory, log_level)


def load_config(source: Path | Mapping[str, str] | None = None) -> Config:
    """Load and validate config from a Path or resolved from env; raise ConfigError."""
    path = source if isinstance(source, Path) else resolve_config_path(source)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"could not read config file {path}: {exc}") from None
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc.msg}") from None
    return load_config_dict(raw)
