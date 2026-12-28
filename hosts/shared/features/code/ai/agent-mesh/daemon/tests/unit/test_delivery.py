import pytest

from agent_mesh.config import DEDUPE_TTL_S, MAX_MSG_BYTES
from agent_mesh.delivery import (
    FAIL_AFTER_SEND,
    FAIL_CONNECT,
    FAIL_HTTP_STATUS,
    Receiver,
    RemoveOutbox,
    SendHttp,
    Sender,
    WriteInbox,
)
from agent_mesh.ulid import MonotonicUlid, encode
from agent_mesh.wire import build_message, encode_payload

DEVICE = "dev-a"
OTHER = "dev-b"
A = encode(1)  # local sender
L = encode(2)  # another local agent
B = encode(3)  # agent on the other device
C = encode(4)  # another agent on the other device
ADDR_A = f"{DEVICE}/{A}"
ADDR_L = f"{DEVICE}/{L}"
ADDR_B = f"{OTHER}/{B}"
ADDR_C = f"{OTHER}/{C}"


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class FakeLiveness:
    def __init__(self):
        self.devices = {OTHER}
        self.remote_agents = {(OTHER, B), (OTHER, C)}
        self.local_agents = {A, L}

    def is_device_alive(self, device):
        return device in self.devices

    def has_agent(self, device, agent):
        return (device, agent) in self.remote_agents

    def is_local_agent_alive(self, agent):
        return agent in self.local_agents


class World:
    def __init__(self):
        self.clock = Clock()
        self.liveness = FakeLiveness()
        ids = MonotonicUlid(clock_ms=lambda: 5000, random_bits=lambda: 0)
        self.receiver = Receiver(DEVICE, self.liveness, self.clock, ids, lambda: 1234)
        self.sender = Sender(DEVICE, self.liveness, self.receiver, self.clock, ids, lambda: 1234)


@pytest.fixture
def world():
    return World()


def mid(number):
    return encode(1000 + number)


def text(number, sender=ADDR_A, target=ADDR_B, body="hi"):
    return build_message(mid(number), sender, target, 1, "text", body)


def submit(world, number, sender=ADDR_A, target=ADDR_B, age=0.0, message=None):
    message = message or text(number, sender, target)
    return world.sender.submit(sender.split("/")[1], message["id"], message, age)


def answer(number, kind="delivered", sender=ADDR_B, target=ADDR_A, body=None):
    if body is None:
        body = {} if kind == "delivered" else {"reason": "agent-not-found"}
    return build_message(encode(9000 + number), sender, target, 1, kind, body, mid(number))


def inbox_writes(actions):
    return [action for action in actions if isinstance(action, WriteInbox)]


def reasons(actions):
    return [
        action.message["body"]["reason"]
        for action in inbox_writes(actions)
        if action.message["kind"] == "undeliverable"
    ]


# Sender


def test_send_http_goes_to_target_path_and_removes_outbox_file(world):
    message = text(1)
    actions = submit(world, 1, message=message)
    assert actions == [
        RemoveOutbox(A, mid(1)),
        SendHttp(OTHER, f"/agent-mesh/v1/msg/{OTHER}/{B}", encode_payload(message), message_id=mid(1)),
    ]


def test_delivered_answer_is_passed_to_sender_inbox(world):
    submit(world, 1)
    reply = answer(1)
    assert world.sender.on_http_answer(mid(1), encode_payload(reply)) == [WriteInbox(A, reply)]


def test_undeliverable_answer_is_passed_to_sender_inbox(world):
    submit(world, 1)
    reply = answer(1, "undeliverable")
    assert world.sender.on_http_answer(mid(1), encode_payload(reply)) == [WriteInbox(A, reply)]


def test_connect_failure_is_device_offline(world):
    submit(world, 1)
    actions = world.sender.on_http_failure(mid(1), FAIL_CONNECT, detail="connection refused")
    assert reasons(actions) == ["device-offline"]
    outcome = inbox_writes(actions)[0]
    assert outcome.agent == A
    assert outcome.message["from"] == ADDR_B
    assert outcome.message["to"] == ADDR_A
    assert outcome.message["reply_to"] == mid(1)


def test_http_413_is_too_large(world):
    submit(world, 1)
    actions = world.sender.on_http_failure(mid(1), FAIL_HTTP_STATUS, status=413)
    assert reasons(actions) == ["too-large"]


@pytest.mark.parametrize("status", [400, 404, 405, 500, 503])
def test_other_http_status_is_rejected_with_status(world, status):
    submit(world, 1)
    actions = world.sender.on_http_failure(mid(1), FAIL_HTTP_STATUS, status=status)
    assert reasons(actions) == ["rejected"]
    assert inbox_writes(actions)[0].message["body"]["detail"] == f"HTTP {status}"


def test_after_send_failure_is_unknown(world):
    submit(world, 1)
    actions = world.sender.on_http_failure(mid(1), FAIL_AFTER_SEND, detail="timed out")
    assert reasons(actions) == ["unknown"]


def test_invalid_or_forged_http_answer_is_rejected(world):
    submit(world, 1)
    actions = world.sender.on_http_answer(mid(1), b"not json")
    assert reasons(actions) == ["rejected"]
    assert inbox_writes(actions)[0].message["body"]["detail"] == "HTTP 200"

    submit(world, 2)
    forged = answer(2, sender=ADDR_C)
    actions = world.sender.on_http_answer(mid(2), encode_payload(forged))
    assert reasons(actions) == ["rejected"]

    submit(world, 3)
    not_an_answer = build_message(encode(9003), ADDR_B, ADDR_A, 1, "text", "x", mid(3))
    actions = world.sender.on_http_answer(mid(3), encode_payload(not_an_answer))
    assert reasons(actions) == ["rejected"]


def test_duplicate_or_unknown_http_results_are_ignored(world):
    assert world.sender.on_http_answer(mid(1), encode_payload(answer(1))) == []
    assert world.sender.on_http_failure(mid(1), FAIL_CONNECT) == []
    submit(world, 1)
    assert len(world.sender.on_http_answer(mid(1), encode_payload(answer(1)))) == 1
    assert world.sender.on_http_answer(mid(1), encode_payload(answer(1))) == []
    assert world.sender.on_http_failure(mid(1), FAIL_CONNECT) == []


def test_next_message_of_a_pair_waits_for_previous_to_finish(world):
    first = submit(world, 1)
    second = submit(world, 2)
    assert len(first) == 2 and second == []
    reply = answer(1)
    after = world.sender.on_http_answer(mid(1), encode_payload(reply))
    assert after == [
        WriteInbox(A, reply),
        RemoveOutbox(A, mid(2)),
        SendHttp(OTHER, f"/agent-mesh/v1/msg/{OTHER}/{B}", encode_payload(text(2)), message_id=mid(2)),
    ]


def test_queued_messages_go_out_in_id_order(world):
    submit(world, 1)
    submit(world, 3)
    submit(world, 2)
    sent = [
        a.message_id
        for a in world.sender.on_http_answer(mid(1), encode_payload(answer(1)))
        if isinstance(a, SendHttp)
    ]
    assert sent == [mid(2)]
    sent = [
        a.message_id
        for a in world.sender.on_http_answer(mid(2), encode_payload(answer(2)))
        if isinstance(a, SendHttp)
    ]
    assert sent == [mid(3)]


def test_http_failure_releases_next_message(world):
    submit(world, 1)
    submit(world, 2)
    actions = world.sender.on_http_failure(mid(1), FAIL_AFTER_SEND)
    assert reasons(actions) == ["unknown"]
    assert [a.message_id for a in actions if isinstance(a, SendHttp)] == [mid(2)]


def test_queued_message_found_offline_gets_its_outcome_and_the_pair_moves_on(world):
    submit(world, 1)
    submit(world, 2)
    submit(world, 3)
    world.liveness.devices.clear()
    actions = world.sender.on_http_answer(mid(1), encode_payload(answer(1)))
    assert reasons(actions) == ["device-offline", "device-offline"]
    assert not [a for a in actions if isinstance(a, SendHttp)]


def test_independent_pairs_do_not_wait_for_each_other(world):
    submit(world, 1)
    other_target = submit(world, 2, target=ADDR_C)
    other_sender = submit(world, 3, sender=ADDR_L)
    assert any(isinstance(a, SendHttp) for a in other_target)
    assert any(isinstance(a, SendHttp) for a in other_sender)


def test_duplicate_submit_of_a_queued_or_pending_message_is_ignored(world):
    submit(world, 1)
    submit(world, 2)
    assert submit(world, 1, age=9) == []
    assert submit(world, 2, age=9) == []


def test_old_file_is_expired_and_never_sent(world):
    actions = submit(world, 1, age=5.1)
    assert actions[0] == RemoveOutbox(A, mid(1))
    assert reasons(actions) == ["expired"]
    assert not [a for a in actions if isinstance(a, SendHttp)]


def test_file_exactly_5_seconds_old_is_still_sent(world):
    assert any(isinstance(a, SendHttp) for a in submit(world, 1, age=5.0))


def test_wrong_from_is_dropped_without_an_outcome(world):
    forged = text(1, sender=f"{DEVICE}/{L}")
    assert world.sender.submit(A, mid(1), forged, 0.0) == [RemoveOutbox(A, mid(1))]
    other_device = text(2, sender=f"{OTHER}/{A}")
    assert world.sender.submit(A, mid(2), other_device, 0.0) == [RemoveOutbox(A, mid(2))]


def test_invalid_mismatched_or_non_text_files_are_dropped(world):
    assert world.sender.submit(A, mid(1), {"v": 1}, 0.0) == [RemoveOutbox(A, mid(1))]
    assert world.sender.submit(A, mid(2), text(1), 0.0) == [RemoveOutbox(A, mid(2))]
    not_text = build_message(mid(3), ADDR_A, ADDR_B, 1, "delivered", {}, mid(1))
    assert world.sender.submit(A, mid(3), not_text, 0.0) == [RemoveOutbox(A, mid(3))]
    assert world.sender.submit("not-an-agent", mid(4), text(4), 0.0) == [
        RemoveOutbox("not-an-agent", mid(4))
    ]


def test_expired_wrong_from_is_dropped_not_expired(world):
    forged = text(1, sender=f"{DEVICE}/{L}")
    assert world.sender.submit(A, mid(1), forged, 9.0) == [RemoveOutbox(A, mid(1))]


def test_offline_device_is_reported_without_sending(world):
    world.liveness.devices.clear()
    actions = submit(world, 1)
    assert actions[0] == RemoveOutbox(A, mid(1))
    assert reasons(actions) == ["device-offline"]
    assert not [a for a in actions if isinstance(a, SendHttp)]


def test_missing_agent_is_reported_without_sending(world):
    world.liveness.remote_agents.discard((OTHER, B))
    actions = submit(world, 1)
    assert reasons(actions) == ["agent-not-found"]
    assert not [a for a in actions if isinstance(a, SendHttp)]


def test_local_target_is_delivered_in_memory(world):
    actions = submit(world, 1, target=ADDR_L)
    assert not [a for a in actions if isinstance(a, SendHttp)]
    assert actions[0] == RemoveOutbox(A, mid(1))
    writes = inbox_writes(actions)
    assert [w.agent for w in writes] == [L, A]
    assert writes[0].message == text(1, target=ADDR_L)
    assert writes[1].message["kind"] == "delivered"
    assert writes[1].message["from"] == ADDR_L
    assert writes[1].message["reply_to"] == mid(1)


def test_local_target_that_is_gone_is_agent_not_found(world):
    world.liveness.local_agents.discard(L)
    actions = submit(world, 1, target=ADDR_L)
    assert [w.agent for w in inbox_writes(actions)] == [A]
    assert reasons(actions) == ["agent-not-found"]


def test_local_target_follows_the_age_rule(world):
    assert reasons(submit(world, 1, target=ADDR_L, age=6)) == ["expired"]


# Read receipts, sender side


def read(number, sender=ADDR_A, target=ADDR_B):
    return build_message(encode(7000 + number), sender, target, 1, "read", {}, mid(number))


def submit_read(world, number, sender=ADDR_A, target=ADDR_B, age=0.0, message=None):
    message = message or read(number, sender, target)
    return world.sender.submit(sender.split("/")[1], message["id"], message, age)


def test_read_to_a_remote_agent_is_sent_once_untracked_and_removed(world):
    message = read(1)
    actions = submit_read(world, 1, message=message)
    assert actions == [
        RemoveOutbox(A, message["id"]),
        SendHttp(OTHER, f"/agent-mesh/v1/msg/{OTHER}/{B}", encode_payload(message)),
    ]
    assert actions[1].message_id is None


def test_read_does_not_wait_for_or_hold_up_text_of_the_same_pair(world):
    first = submit(world, 1)
    assert any(isinstance(a, SendHttp) for a in first)
    assert any(isinstance(a, SendHttp) for a in submit_read(world, 2))
    assert submit_read(world, 2, age=1) != []


def test_read_to_an_offline_device_or_missing_agent_is_dropped_silently(world):
    world.liveness.remote_agents.discard((OTHER, B))
    assert submit_read(world, 1) == [RemoveOutbox(A, encode(7001))]
    world.liveness.remote_agents.add((OTHER, B))
    world.liveness.devices.clear()
    assert submit_read(world, 2) == [RemoveOutbox(A, encode(7002))]


def test_expired_read_is_dropped_without_an_outcome(world):
    assert submit_read(world, 1, age=5.1) == [RemoveOutbox(A, encode(7001))]
    assert submit_read(world, 2, target=ADDR_L, age=5.1) == [RemoveOutbox(A, encode(7002))]
    assert any(isinstance(a, SendHttp) for a in submit_read(world, 3, age=5.0))


def test_read_with_a_wrong_from_is_dropped(world):
    forged = read(1, sender=f"{DEVICE}/{L}")
    assert world.sender.submit(A, forged["id"], forged, 0.0) == [RemoveOutbox(A, forged["id"])]
    other_device = read(2, sender=f"{OTHER}/{A}")
    assert world.sender.submit(A, other_device["id"], other_device, 0.0) == [
        RemoveOutbox(A, other_device["id"])
    ]
    no_reply_to = build_message(encode(7003), ADDR_A, ADDR_B, 1, "read", {})
    assert world.sender.submit(A, no_reply_to["id"], no_reply_to, 0.0) == [
        RemoveOutbox(A, no_reply_to["id"])
    ]


def test_read_to_a_local_agent_goes_through_the_receiver(world):
    message = read(1, target=ADDR_L)
    actions = submit_read(world, 1, target=ADDR_L, message=message)
    assert actions == [RemoveOutbox(A, message["id"]), WriteInbox(L, message)]


def test_read_to_a_local_agent_that_is_gone_is_dropped_silently(world):
    world.liveness.local_agents.discard(L)
    assert submit_read(world, 1, target=ADDR_L) == [RemoveOutbox(A, encode(7001))]


# Receiver


def raw_text(number, sender=ADDR_B, target=ADDR_A, body="hi"):
    return encode_payload(text(number, sender, target, body))


def test_text_is_written_to_inbox_and_returns_delivered_answer(world):
    message = text(1, ADDR_B, ADDR_A)
    writes, reply = world.receiver.handle(raw_text(1))
    assert writes == [WriteInbox(A, message)]
    assert reply is not None
    assert (reply["kind"], reply["body"], reply["reply_to"]) == ("delivered", {}, mid(1))
    assert (reply["from"], reply["to"]) == (ADDR_A, ADDR_B)


def test_duplicate_is_re_answered_identically_and_not_delivered_again(world):
    writes1, reply1 = world.receiver.handle(raw_text(1))
    writes2, reply2 = world.receiver.handle(raw_text(1))
    assert len(writes1) == 1
    assert writes2 == []
    assert reply2 == reply1


def test_duplicate_of_a_refused_message_gets_the_same_refusal(world):
    world.liveness.local_agents.discard(A)
    writes1, reply1 = world.receiver.handle(raw_text(1))
    world.liveness.local_agents.add(A)
    writes2, reply2 = world.receiver.handle(raw_text(1))
    assert writes1 == [] and writes2 == []
    assert reply2 == reply1
    assert reply1["body"]["reason"] == "agent-not-found"


def test_dedupe_is_forgotten_after_24_hours(world):
    world.receiver.handle(raw_text(1))
    world.clock.now += DEDUPE_TTL_S - 1
    assert world.receiver.handle(raw_text(1))[0] == []
    world.clock.now += 2
    assert len(world.receiver.handle(raw_text(1))[0]) == 1


def padded(body_size, number=1):
    base = len(raw_text(number, body=""))
    return raw_text(number, body="x" * (body_size - base))


def test_message_is_too_large_at_65537_bytes_but_not_at_65536(world):
    assert len(padded(MAX_MSG_BYTES)) == MAX_MSG_BYTES
    writes, reply = world.receiver.handle(padded(MAX_MSG_BYTES, 1))
    assert len(writes) == 1 and reply["kind"] == "delivered"
    writes, reply = world.receiver.handle(padded(MAX_MSG_BYTES + 1, 2))
    assert writes == []
    assert reply["kind"] == "undeliverable"
    assert reply["body"]["reason"] == "too-large"


def test_the_11th_message_within_a_minute_is_rate_limited_and_it_recovers(world):
    for number in range(1, 11):
        writes, reply = world.receiver.handle(raw_text(number))
        assert len(writes) == 1 and reply["kind"] == "delivered"
        world.clock.now += 1
    writes, reply = world.receiver.handle(raw_text(11))
    assert writes == [] and reply["body"]["reason"] == "rate-limited"
    # The first arrival was at 100; at 160 it leaves the window.
    world.clock.now = 159.9
    assert world.receiver.handle(raw_text(12))[1]["body"]["reason"] == "rate-limited"
    world.clock.now = 170.0
    assert len(world.receiver.handle(raw_text(13))[0]) == 1


def test_rate_limited_arrivals_keep_counting(world):
    for number in range(1, 12):
        world.receiver.handle(raw_text(number))
    world.clock.now = 130
    assert world.receiver.handle(raw_text(12))[1]["body"]["reason"] == "rate-limited"
    world.clock.now = 159
    assert world.receiver.handle(raw_text(13))[1]["body"]["reason"] == "rate-limited"
    world.clock.now = 160
    assert len(world.receiver.handle(raw_text(14))[0]) == 1


def test_rate_limit_is_per_sender_and_target(world):
    for number in range(1, 12):
        world.receiver.handle(raw_text(number))
    assert len(world.receiver.handle(raw_text(20, sender=ADDR_C))[0]) == 1
    assert len(world.receiver.handle(raw_text(21, target=ADDR_L))[0]) == 1


def test_duplicates_do_not_count_toward_the_rate_limit(world):
    for _ in range(20):
        world.receiver.handle(raw_text(1))
    for number in range(2, 11):
        assert len(world.receiver.handle(raw_text(number))[0]) == 1


def test_missing_target_agent_is_answered_agent_not_found(world):
    world.liveness.local_agents.discard(A)
    writes, reply = world.receiver.handle(raw_text(1))
    assert writes == []
    assert reply["body"]["reason"] == "agent-not-found"


def test_answers_are_never_answered(world):
    delivered = encode_payload(answer(1, sender=ADDR_B, target=ADDR_A))
    undeliverable = encode_payload(answer(2, "undeliverable", sender=ADDR_B, target=ADDR_A))
    assert world.receiver.handle(delivered) == ([], None)
    assert world.receiver.handle(undeliverable) == ([], None)


def test_unknown_kinds_are_skipped(world):
    message = build_message(mid(1), ADDR_B, ADDR_A, 1, "ping", "x")
    assert world.receiver.handle(encode_payload(message)) == ([], None)


def test_garbage_and_messages_for_another_device_are_dropped(world):
    assert world.receiver.handle(b"not json") == ([], None)
    assert world.receiver.handle(raw_text(1, target=ADDR_C)) == ([], None)
    assert world.receiver.handle(b'{"v": 1}') == ([], None)


@pytest.mark.parametrize("content", [[], "text", 7, True])
def test_outbox_file_that_is_not_an_object_is_removed(world, content):
    assert world.sender.submit(A, mid(1), content, 0.0) == [RemoveOutbox(A, mid(1))]


# Read receipts, receiver side


def raw_read(number, sender=ADDR_B, target=ADDR_A):
    return encode_payload(read(number, sender, target))


def test_read_is_written_to_the_inbox_and_never_answered(world):
    assert world.receiver.handle(raw_read(1)) == ([WriteInbox(A, read(1, ADDR_B, ADDR_A))], None)


def test_read_for_an_agent_that_is_not_alive_is_dropped(world):
    world.liveness.local_agents.discard(A)
    assert world.receiver.handle(raw_read(1)) == ([], None)


def test_duplicate_read_is_dropped_until_the_dedupe_expires(world):
    assert len(world.receiver.handle(raw_read(1))[0]) == 1
    assert world.receiver.handle(raw_read(1)) == ([], None)
    world.clock.now += DEDUPE_TTL_S + 1
    assert len(world.receiver.handle(raw_read(1))[0]) == 1


def test_read_dropped_for_a_dead_agent_is_not_remembered(world):
    world.liveness.local_agents.discard(A)
    world.receiver.handle(raw_read(1))
    world.liveness.local_agents.add(A)
    assert len(world.receiver.handle(raw_read(1))[0]) == 1


def test_read_is_not_rate_limited_and_does_not_touch_the_text_answer_cache(world):
    for number in range(1, 15):
        assert len(world.receiver.handle(raw_read(number))[0]) == 1
    writes, reply = world.receiver.handle(raw_text(1))
    assert writes == [WriteInbox(A, text(1, ADDR_B, ADDR_A))]
    assert reply["kind"] == "delivered"
