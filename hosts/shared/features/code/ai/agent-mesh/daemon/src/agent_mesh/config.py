"""Protocol constants and environment parsing: the contract every module shares."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

ROOT = "agent-mesh/v1"
PROTOCOL_VERSION = 1

BEAT_S = 2
DEVICE_TIMEOUT_S = 7
AGENT_HANG_S = 15
OUTBOX_MAX_AGE_S = 5
PUBACK_TIMEOUT_S = 5
ANSWER_TIMEOUT_S = 10
DEDUPE_TTL_S = 86400
RATE_WINDOW_S = 60
RATE_MAX = 10
MAX_MSG_BYTES = 65536
INBOX_TTL_S = 86400
KEEPALIVE_S = 5
POLL_S = 0.25
RECENT_RUNS = 8
RECONNECT_BACKOFF = (1, 2, 4, 5)

DEFAULT_PORT = 1883
DEFAULT_LOG_LEVEL = "INFO"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

# Names that become path components are checked against these before use.
DEVICE_RE = re.compile(r"^[a-z0-9-]+$")
ULID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


class ConfigError(ValueError):
    """The environment does not describe a valid daemon configuration."""


@dataclass(frozen=True)
class Config:
    device: str
    broker: str
    port: int
    directory: Path
    log_level: str


def is_device_name(value: object) -> bool:
    # fullmatch semantics: "$" alone would accept a trailing newline.
    return isinstance(value, str) and DEVICE_RE.fullmatch(value) is not None


def is_ulid(value: object) -> bool:
    return isinstance(value, str) and ULID_RE.fullmatch(value) is not None


def load_config(env: Mapping[str, str]) -> Config:
    """Build the configuration from environment variables; raise ConfigError."""
    device = env.get("AGENT_MESH_DEVICE", "")
    if not device:
        raise ConfigError("AGENT_MESH_DEVICE is required")
    if not is_device_name(device):
        raise ConfigError(
            f"AGENT_MESH_DEVICE {device!r} must contain only lowercase letters, digits and '-'"
        )

    broker = env.get("AGENT_MESH_BROKER", "")
    if not broker:
        raise ConfigError("AGENT_MESH_BROKER is required")

    port_text = env.get("AGENT_MESH_PORT") or str(DEFAULT_PORT)
    try:
        port = int(port_text)
    except ValueError:
        raise ConfigError(f"AGENT_MESH_PORT {port_text!r} is not a number") from None
    if not 1 <= port <= 65535:
        raise ConfigError(f"AGENT_MESH_PORT {port} is out of range 1-65535")

    directory = Path(env.get("AGENT_MESH_DIR") or "~/.cache/agent-mesh").expanduser()

    log_level = (env.get("AGENT_MESH_LOG_LEVEL") or DEFAULT_LOG_LEVEL).upper()
    if log_level not in LOG_LEVELS:
        raise ConfigError(
            f"AGENT_MESH_LOG_LEVEL {log_level!r} must be one of {', '.join(LOG_LEVELS)}"
        )

    return Config(device, broker, port, directory, log_level)
