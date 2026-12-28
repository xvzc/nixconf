import copy

import pytest

from agent_mesh import wire
from agent_mesh.config import MAX_MSG_BYTES, ROOT
from agent_mesh.wire import Topic, WireError

A1 = "01JDV1Z4R8C2B7K9M3N5P7Q1S3"
A2 = "01JDV1Y0A2B4C6D8E0F2G4H6J8"
RUN = "01JDW0A1B2C3D4E5F6G7H8J9K0"
MID = "01JDV2Q8K3X9M4N5P6R7S8T9V0"


def record(**overrides):
    base = {
        "v": 1,
        "client_type": "claude-code",
        "device": "macbook-air-m2",
        "agent_id": A1,
        "session_id": "d49d075b-ef2f-48ba-a55d-a5c59dafb735",
        "started_at": 1795711500000,
        "name": "nixconf-darwin",
        "state": "busy",
        "cwd": "/Users/kazusa/nixconf",
        "pid": 57274,
        "updated_at": 1795711579386,
        "data": {"title": "nixconf-darwin"},
    }
    return {**base, **overrides}


def message(**overrides):
    base = {
        "v": 1,
        "id": MID,
        "from": f"macbook-air-m2/{A1}",
        "to": f"nixos-desktop-01/{A2}",
        "ts": 1795711579386,
        "kind": "text",
        "body": "Is the build on your side done?",
        "reply_to": None,
    }
    return {**base, **overrides}


# Topics

TOPIC_TABLE = [
    (f"{ROOT}/hello/nixos-desktop-01", Topic(wire.HELLO, "nixos-desktop-01")),
    (f"{ROOT}/beat/nixos-desktop-01", Topic(wire.BEAT, "nixos-desktop-01")),
    (f"{ROOT}/leave/nixos-desktop-01", Topic(wire.LEAVE_DEVICE, "nixos-desktop-01")),
    (f"{ROOT}/join/macbook-air-m2/{A1}", Topic(wire.JOIN, "macbook-air-m2", A1)),
    (f"{ROOT}/state/macbook-air-m2/{A1}", Topic(wire.STATE, "macbook-air-m2", A1)),
    (f"{ROOT}/leave/macbook-air-m2/{A1}", Topic(wire.LEAVE_AGENT, "macbook-air-m2", A1)),
    (f"{ROOT}/msg/macbook-air-m2/{A1}", Topic(wire.MSG, "macbook-air-m2", A1)),
]


@pytest.mark.parametrize("topic, parts", TOPIC_TABLE)
def test_topic_build_and_parse_roundtrip(topic, parts):
    assert wire.build_topic(*parts) == topic
    assert wire.parse_topic(topic) == parts


@pytest.mark.parametrize(
    "topic",
    [
        "other/v1/hello/x",
        f"{ROOT}",
        f"{ROOT}/",
        f"{ROOT}/hello",
        f"{ROOT}/hello/x/{A1}",
        f"{ROOT}/join/x",
        f"{ROOT}/bogus/x",
        f"{ROOT}/hello/UPPER",
        f"{ROOT}/hello/..",
        f"{ROOT}/msg/x/../../etc",
        f"{ROOT}/msg/x/{A1}/extra",
        f"{ROOT}/msg/x/not-a-ulid",
        f"{ROOT}/msg/x/{A1.lower()}",
    ],
)
def test_parse_topic_rejects(topic):
    with pytest.raises(WireError):
        wire.parse_topic(topic)


def test_build_topic_rejects_bad_parts():
    with pytest.raises(WireError):
        wire.build_topic(wire.HELLO, "../x")
    with pytest.raises(WireError):
        wire.build_topic(wire.MSG, "x", "../x")
    with pytest.raises(WireError):
        wire.build_topic(wire.MSG, "x")
    with pytest.raises(WireError):
        wire.build_topic(wire.HELLO, "x", A1)
    with pytest.raises(WireError):
        wire.build_topic("nope", "x")


@pytest.mark.parametrize("topic, parts", TOPIC_TABLE)
def test_path_build_and_parse_roundtrip(topic, parts):
    path = f"/{topic}"
    assert wire.build_path(*parts) == path
    assert wire.parse_path(path) == parts


@pytest.mark.parametrize(
    "path",
    [
        f"{ROOT}/hello/x",
        "/",
        f"/{ROOT}/hello/x?foo=1",
        f"/{ROOT}/bogus/x",
        f"/{ROOT}/msg/x/not-a-ulid",
    ],
)
def test_parse_path_rejects(path):
    with pytest.raises(WireError):
        wire.parse_path(path)


def test_addresses():
    assert wire.format_address("x", A1) == f"x/{A1}"
    assert wire.parse_address(f"x/{A1}") == ("x", A1)
    for bad in (A1, "x/", "X/" + A1, f"x/{A1}/y", "../x", 5, None):
        with pytest.raises(WireError):
            wire.parse_address(bad)
    with pytest.raises(WireError):
        wire.format_address("x", "../x")


# Payload encoding


def test_encode_decode_payload():
    raw = wire.encode_payload({"body": "a\nb é"})
    assert b"\n" not in raw
    assert wire.decode_payload(raw) == {"body": "a\nb é"}


def test_decode_payload_rejects():
    for raw in (b"[1]", b"not json", b"\xff", b'{"a":\n1}', b'{"a":1}\n', b""):
        with pytest.raises(WireError):
            wire.decode_payload(raw)


def test_encode_payload_size_limit():
    with pytest.raises(WireError):
        wire.encode_payload({"body": "x" * 100}, max_bytes=50)
    wire.encode_payload({"body": "x"}, max_bytes=50)


def test_is_too_large():
    assert not wire.is_too_large(b"x" * MAX_MSG_BYTES)
    assert wire.is_too_large(b"x" * (MAX_MSG_BYTES + 1))


# Agent record


def test_agent_record_valid():
    wire.validate_agent_record(record())
    minimal = record()
    for key in ("cwd", "data"):
        del minimal[key]
    wire.validate_agent_record(minimal)
    wire.validate_agent_record(record(extra_field=1))


def test_agent_record_accepts_unknown_states():
    wire.validate_agent_record(record(state="sleeping"))


def test_agent_record_ended_only_when_allowed():
    with pytest.raises(WireError):
        wire.validate_agent_record(record(state="ended"))
    wire.validate_agent_record(record(state="ended"), allow_ended=True)


@pytest.mark.parametrize(
    "overrides",
    [
        {"v": 2},
        {"v": True},
        {"client_type": ""},
        {"device": "Mac"},
        {"device": "../x"},
        {"agent_id": "../x"},
        {"agent_id": A1.lower()},
        {"session_id": 5},
        {"started_at": "1"},
        {"started_at": True},
        {"started_at": -1},
        {"name": None},
        {"state": ""},
        {"state": 1},
        {"cwd": 5},
        {"pid": 0},
        {"pid": "5"},
        {"updated_at": 1.5},
        {"data": []},
    ],
)
def test_agent_record_invalid(overrides):
    with pytest.raises(WireError):
        wire.validate_agent_record(record(**overrides))


@pytest.mark.parametrize("key", ["v", "client_type", "device", "agent_id", "session_id", "started_at", "name", "state", "pid", "updated_at"])
def test_agent_record_required(key):
    rec = record()
    del rec[key]
    with pytest.raises(WireError):
        wire.validate_agent_record(rec)


def test_agent_record_not_object():
    with pytest.raises(WireError):
        wire.validate_agent_record([])


# Hello, beat, events, leaves


def test_hello():
    assert wire.validate_hello(wire.build_hello(RUN))
    with pytest.raises(WireError):
        wire.validate_hello({"v": 1, "run": "x"})
    with pytest.raises(WireError):
        wire.validate_hello({"v": 2, "run": RUN})


def test_beat():
    payload = wire.build_beat("macbook-air-m2", RUN, 3, [record()])
    wire.validate_beat(payload)
    wire.validate_beat(payload, device="macbook-air-m2")
    wire.validate_beat(wire.build_beat("macbook-air-m2", RUN, 3, []))


def test_beat_rejects():
    good = wire.build_beat("macbook-air-m2", RUN, 3, [record()])
    with pytest.raises(WireError):
        wire.validate_beat(good, device="other")
    for change in (
        {"device": "UPPER"},
        {"run": "x"},
        {"seq": -1},
        {"seq": "1"},
        {"agents": {}},
        {"agents": [record(device="other")]},
        {"agents": [record(state="ended")]},
        {"agents": [record(agent_id="../x")]},
    ):
        with pytest.raises(WireError):
            wire.validate_beat({**copy.deepcopy(good), **change})


def test_agent_event():
    payload = wire.build_agent_event(RUN, 4, record())
    wire.validate_agent_event(payload)
    wire.validate_agent_event(payload, device="macbook-air-m2", agent=A1)
    with pytest.raises(WireError):
        wire.validate_agent_event(payload, device="other")
    with pytest.raises(WireError):
        wire.validate_agent_event(payload, agent=A2)
    with pytest.raises(WireError):
        wire.validate_agent_event({**payload, "agent": record(agent_id="../x")})
    with pytest.raises(WireError):
        wire.validate_agent_event({**payload, "seq": None})


def test_device_leave_with_and_without_seq():
    wire.validate_device_leave(wire.build_leave(RUN, 5))
    will = wire.build_leave(RUN)
    assert "seq" not in will
    wire.validate_device_leave(will)
    with pytest.raises(WireError):
        wire.validate_device_leave({**will, "seq": "5"})
    with pytest.raises(WireError):
        wire.validate_device_leave({"v": 1})


def test_agent_leave_needs_seq():
    wire.validate_agent_leave(wire.build_leave(RUN, 0))
    with pytest.raises(WireError):
        wire.validate_agent_leave(wire.build_leave(RUN))


# Messages


def test_message_valid():
    wire.validate_message(message())
    wire.validate_message(message(), device="nixos-desktop-01", agent=A2)
    wire.validate_message(message(body={"anything": 1}, kind="future-kind"))
    wire.validate_message(message(reply_to=MID))
    no_reply = message()
    del no_reply["reply_to"]
    wire.validate_message(no_reply)


def test_message_build_matches_validation():
    payload = wire.build_message(MID, f"x/{A1}", f"y/{A2}", 1, "text", "hi")
    assert payload["reply_to"] is None
    wire.validate_message(payload)


@pytest.mark.parametrize(
    "overrides",
    [
        {"v": 2},
        {"id": "x"},
        {"id": "../x"},
        {"from": "../x"},
        {"from": A1},
        {"to": "UPPER/" + A2},
        {"to": f"nixos-desktop-01/../{A2}"},
        {"ts": "1"},
        {"kind": ""},
        {"kind": 5},
        {"body": 5},
        {"body": None},
        {"body": {"a": 1}},  # text needs a string
        {"reply_to": "x"},
        {"reply_to": 5},
    ],
)
def test_message_invalid(overrides):
    with pytest.raises(WireError):
        wire.validate_message(message(**overrides))


def test_message_to_must_match_topic():
    with pytest.raises(WireError):
        wire.validate_message(message(), device="other")
    with pytest.raises(WireError):
        wire.validate_message(message(), agent=A1)


def test_delivered_and_undeliverable_messages():
    wire.validate_message(message(kind="delivered", body={}, reply_to=MID))
    wire.validate_message(
        message(kind="undeliverable", body={"reason": "device-offline", "detail": "no heartbeat for 7 s"}, reply_to=MID)
    )
    wire.validate_message(message(kind="undeliverable", body={"reason": "new-reason"}, reply_to=MID))
    for overrides in (
        {"kind": "delivered", "body": {}},  # no reply_to
        {"kind": "delivered", "body": "x", "reply_to": MID},
        {"kind": "undeliverable", "body": {"reason": "unknown"}},
        {"kind": "undeliverable", "body": {}, "reply_to": MID},
        {"kind": "undeliverable", "body": {"reason": "unknown", "detail": 5}, "reply_to": MID},
    ):
        with pytest.raises(WireError):
            wire.validate_message(message(**overrides))


def test_read_message_needs_reply_to_and_an_object_body():
    wire.validate_message(message(kind="read", body={}, reply_to=MID))
    wire.validate_message(message(kind="read", body={"ignored": 1}, reply_to=MID))
    for overrides in (
        {"kind": "read", "body": {}},  # no reply_to
        {"kind": "read", "body": "x", "reply_to": MID},
        {"kind": "read", "body": {}, "reply_to": "not-a-ulid"},
    ):
        with pytest.raises(WireError):
            wire.validate_message(message(**overrides))


def test_body_validators():
    wire.validate_delivered_body({})
    wire.validate_undeliverable_body({"reason": "expired"})
    for body in ("x", None, []):
        with pytest.raises(WireError):
            wire.validate_delivered_body(body)
        with pytest.raises(WireError):
            wire.validate_undeliverable_body(body)


@pytest.mark.parametrize("payload", [[], "text", 7, None, True])
@pytest.mark.parametrize(
    "validator",
    [
        wire.validate_hello,
        wire.validate_beat,
        wire.validate_agent_event,
        wire.validate_device_leave,
        wire.validate_agent_leave,
        wire.validate_message,
    ],
)
def test_validators_reject_a_payload_that_is_not_an_object(validator, payload):
    with pytest.raises(WireError):
        validator(payload)


def test_deeply_nested_payload_is_a_wire_error():
    with pytest.raises(WireError):
        wire.decode_payload(b"[" * 1_000_000 + b"]" * 1_000_000)
