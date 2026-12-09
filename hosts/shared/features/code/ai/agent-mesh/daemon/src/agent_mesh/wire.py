"""Wire format: topics, payload encoding, and validators and builders for every payload."""

import json
from typing import Any, NamedTuple, Optional

from .config import MAX_MSG_BYTES, PROTOCOL_VERSION, ROOT, is_device_name, is_ulid

# Topic kinds, one per row of the protocol's Topics table.
HELLO = "hello"
BEAT = "beat"
LEAVE_DEVICE = "leave_device"
JOIN = "join"
STATE = "state"
LEAVE_AGENT = "leave_agent"
MSG = "msg"

# Message kinds.
TEXT = "text"
READ = "read"
DELIVERED = "delivered"
UNDELIVERABLE = "undeliverable"

# The states this version knows. A record may carry any other non-empty state, which
# readers show as unknown; `ended` is the exception, valid only in local files.
AGENT_STATES = ("busy", "idle", "waiting")
ENDED = "ended"


class WireError(ValueError):
    """A topic or payload does not follow the protocol."""


class Topic(NamedTuple):
    kind: str
    device: str
    agent: Optional[str] = None


# (kind, first level, has an agent level)
_TOPIC_SHAPES = {
    HELLO: ("hello", False),
    BEAT: ("beat", False),
    LEAVE_DEVICE: ("leave", False),
    JOIN: ("join", True),
    STATE: ("state", True),
    LEAVE_AGENT: ("leave", True),
    MSG: ("msg", True),
}
_KIND_BY_LEVELS = {(level, has_agent): kind for kind, (level, has_agent) in _TOPIC_SHAPES.items()}


def build_topic(kind: str, device: str, agent: Optional[str] = None) -> str:
    """The full topic; the device and agent are validated because they become path components."""
    if kind not in _TOPIC_SHAPES:
        raise WireError(f"unknown topic kind {kind!r}")
    level, has_agent = _TOPIC_SHAPES[kind]
    if not is_device_name(device):
        raise WireError(f"invalid device name {device!r}")
    if has_agent != (agent is not None):
        raise WireError(f"topic kind {kind!r} {'needs' if has_agent else 'takes no'} an agent")
    if agent is None:
        return f"{ROOT}/{level}/{device}"
    if not is_ulid(agent):
        raise WireError(f"invalid agent ID {agent!r}")
    return f"{ROOT}/{level}/{device}/{agent}"


def parse_topic(topic: str) -> Topic:
    """Map a full topic to its parts; raise WireError for anything else, including unsafe names."""
    prefix = ROOT + "/"
    if not topic.startswith(prefix):
        raise WireError(f"topic outside {ROOT}: {topic!r}")
    levels = topic[len(prefix):].split("/")
    kind = _KIND_BY_LEVELS.get((levels[0], len(levels) == 3)) if len(levels) in (2, 3) else None
    if kind is None:
        raise WireError(f"unknown topic {topic!r}")
    device = levels[1]
    agent = levels[2] if len(levels) == 3 else None
    if not is_device_name(device) or (agent is not None and not is_ulid(agent)):
        raise WireError(f"invalid name in topic {topic!r}")
    return Topic(kind, device, agent)


def subscription_filters(device: str) -> list[str]:
    """The seven filters a daemon subscribes to, and nothing else."""
    if not is_device_name(device):
        raise WireError(f"invalid device name {device!r}")
    return [
        f"{ROOT}/{suffix}"
        for suffix in (
            "hello/+",
            "beat/+",
            "leave/+",
            "join/+/+",
            "state/+/+",
            "leave/+/+",
            f"msg/{device}/+",
        )
    ]


def format_address(device: str, agent: str) -> str:
    if not is_device_name(device) or not is_ulid(agent):
        raise WireError(f"invalid address parts {device!r}, {agent!r}")
    return f"{device}/{agent}"


def parse_address(address: object) -> tuple[str, str]:
    """Split `<device>/<agent>`; raise WireError unless both parts are safe."""
    if not isinstance(address, str):
        raise WireError(f"address is not a string: {address!r}")
    device, separator, agent = address.partition("/")
    if not separator or not is_device_name(device) or not is_ulid(agent):
        raise WireError(f"invalid address {address!r}")
    return device, agent


def encode_payload(payload: dict, max_bytes: Optional[int] = None) -> bytes:
    """One-line UTF-8 JSON; raise WireError if it exceeds `max_bytes`."""
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if max_bytes is not None and len(raw) > max_bytes:
        raise WireError(f"payload is {len(raw)} bytes, over {max_bytes}")
    return raw


def decode_payload(raw: bytes) -> dict:
    """Parse a one-line UTF-8 JSON object. Size is not checked here: see `is_too_large`."""
    if b"\n" in raw or b"\r" in raw:
        raise WireError("payload spans more than one line")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError as error:
        raise WireError(f"payload is not UTF-8 JSON: {error}") from None
    except RecursionError:
        raise WireError("payload is nested too deeply") from None
    if not isinstance(payload, dict):
        raise WireError("payload is not a JSON object")
    return payload


def is_too_large(raw: bytes) -> bool:
    """Whether a whole message exceeds the protocol's size limit."""
    return len(raw) > MAX_MSG_BYTES


# Validators. Each returns its argument unchanged, ignoring unknown fields, or raises WireError.


def _number(payload: dict, key: str, minimum: int = 0) -> int:
    value = payload.get(key)
    # bool is an int in Python but never a protocol number.
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise WireError(f"{key!r} must be an integer >= {minimum}")
    return value


def _text(payload: dict, key: str, allow_empty: bool = False) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or (not value and not allow_empty):
        raise WireError(f"{key!r} must be a non-empty string")
    return value


def _version(payload: dict) -> None:
    # Every validator starts here, so none of them fails on a payload that is not an object.
    if not isinstance(payload, dict):
        raise WireError("payload is not an object")
    if payload.get("v") != PROTOCOL_VERSION or isinstance(payload.get("v"), bool):
        raise WireError(f"'v' must be {PROTOCOL_VERSION}")


def _device(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not is_device_name(value):
        raise WireError(f"{key!r} must be a device name")
    return value


def _ulid(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not is_ulid(value):
        raise WireError(f"{key!r} must be a ULID")
    return value


def validate_agent_record(record: Any, allow_ended: bool = False) -> dict:
    """An agent record. `ended` is valid only in local files, so the wire passes allow_ended=False."""
    if not isinstance(record, dict):
        raise WireError("agent record is not an object")
    _version(record)
    _text(record, "client_type")
    _device(record, "device")
    _ulid(record, "agent_id")
    _text(record, "session_id")
    _number(record, "started_at")
    _text(record, "name", allow_empty=True)
    state = _text(record, "state")
    if state == ENDED and not allow_ended:
        raise WireError("'state' must not be ended on the wire")
    if "cwd" in record and not isinstance(record["cwd"], str):
        raise WireError("'cwd' must be a string")
    _number(record, "pid", minimum=1)
    _number(record, "updated_at")
    if "data" in record and not isinstance(record["data"], dict):
        raise WireError("'data' must be an object")
    return record


def validate_hello(payload: dict) -> dict:
    _version(payload)
    _ulid(payload, "run")
    return payload


def validate_beat(payload: dict, device: Optional[str] = None) -> dict:
    """A heartbeat. With `device` (the topic's), the payload and every record must be that device's."""
    _version(payload)
    sender = _device(payload, "device")
    if device is not None and sender != device:
        raise WireError(f"heartbeat device {sender!r} does not match topic device {device!r}")
    _ulid(payload, "run")
    _number(payload, "seq")
    agents = payload.get("agents")
    if not isinstance(agents, list):
        raise WireError("'agents' must be a list")
    for record in agents:
        validate_agent_record(record)
        if record["device"] != sender:
            raise WireError("agent record of another device in a heartbeat")
    return payload


def validate_agent_event(
    payload: dict, device: Optional[str] = None, agent: Optional[str] = None
) -> dict:
    """The payload of `join` and `state`. With `device` and `agent` (the topic's), the record must match."""
    _version(payload)
    _ulid(payload, "run")
    _number(payload, "seq")
    record = validate_agent_record(payload.get("agent"))
    if device is not None and record["device"] != device:
        raise WireError("agent record device does not match the topic")
    if agent is not None and record["agent_id"] != agent:
        raise WireError("agent record ID does not match the topic")
    return payload


def validate_device_leave(payload: dict) -> dict:
    """`leave/<device>`: a clean leave has `seq`, the Will has none."""
    _version(payload)
    _ulid(payload, "run")
    if "seq" in payload:
        _number(payload, "seq")
    return payload


def validate_agent_leave(payload: dict) -> dict:
    """`leave/<device>/<agent>`: always has `seq`."""
    _version(payload)
    _ulid(payload, "run")
    _number(payload, "seq")
    return payload


def validate_message(payload: dict, device: Optional[str] = None, agent: Optional[str] = None) -> dict:
    """A message. With `device` and `agent` (the topic's), `to` must equal that address."""
    _version(payload)
    _ulid(payload, "id")
    parse_address(payload.get("from"))
    to_device, to_agent = parse_address(payload.get("to"))
    if (device is not None and to_device != device) or (agent is not None and to_agent != agent):
        raise WireError("'to' does not match the topic")
    _number(payload, "ts")
    kind = _text(payload, "kind")
    body = payload.get("body")
    if not isinstance(body, (str, dict)):
        raise WireError("'body' must be a string or an object")
    reply_to = payload.get("reply_to")
    if reply_to is not None and not is_ulid(reply_to):
        raise WireError("'reply_to' must be a ULID or null")
    if kind == TEXT and not isinstance(body, str):
        raise WireError("'body' of a text message must be a string")
    if kind in (DELIVERED, UNDELIVERABLE, READ):
        if reply_to is None:
            raise WireError(f"{kind} needs 'reply_to'")
        if not isinstance(body, dict):
            raise WireError(f"'body' of {kind} must be an object")
    if kind == UNDELIVERABLE:
        validate_undeliverable_body(body)
    return payload


def validate_undeliverable_body(body: Any) -> dict:
    """`{ "reason": "...", "detail": "..." }`; unknown reasons are accepted, as the protocol may add some."""
    if not isinstance(body, dict):
        raise WireError("undeliverable body is not an object")
    _text(body, "reason")
    if "detail" in body and not isinstance(body["detail"], str):
        raise WireError("'detail' must be a string")
    return body


def validate_delivered_body(body: Any) -> dict:
    """`{}`; extra fields are ignored."""
    if not isinstance(body, dict):
        raise WireError("delivered body is not an object")
    return body


# Builders.


def build_hello(run: str) -> dict:
    return {"v": PROTOCOL_VERSION, "run": run}


def build_beat(device: str, run: str, seq: int, agents: list[dict]) -> dict:
    return {"v": PROTOCOL_VERSION, "device": device, "run": run, "seq": seq, "agents": agents}


def build_agent_event(run: str, seq: int, agent: dict) -> dict:
    return {"v": PROTOCOL_VERSION, "run": run, "seq": seq, "agent": agent}


def build_leave(run: str, seq: Optional[int] = None) -> dict:
    """A leave payload; without `seq` it is the Will."""
    payload: dict = {"v": PROTOCOL_VERSION, "run": run}
    if seq is not None:
        payload["seq"] = seq
    return payload


def build_message(
    message_id: str,
    sender: str,
    target: str,
    ts: int,
    kind: str,
    body: Any,
    reply_to: Optional[str] = None,
) -> dict:
    return {
        "v": PROTOCOL_VERSION,
        "id": message_id,
        "from": sender,
        "to": target,
        "ts": ts,
        "kind": kind,
        "body": body,
        "reply_to": reply_to,
    }
