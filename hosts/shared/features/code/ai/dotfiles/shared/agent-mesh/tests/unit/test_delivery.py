import pytest

from agent_mesh.config import MAX_MSG_BYTES, DEDUPE_TTL_S
from agent_mesh.delivery import (
    Publish,
    Receiver,
    RemoveOutbox,
    Sender,
    WriteInbox,
)
from agent_mesh.ulid import MonotonicUlid, encode
from agent_mesh.wire import build_message, decode_payload, encode_payload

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


def test_publish_goes_to_the_target_topic_and_removes_the_outbox_file(world):
    message = text(1)
    actions = submit(world, 1, message=message)
    assert actions == [
        RemoveOutbox(A, mid(1)),
        Publish(f"agent-mesh/v1/msg/{OTHER}/{B}", encode_payload(message), puback_for=mid(1)),
    ]


def test_delivered_answer_is_passed_to_the_sender_inbox(world):
    submit(world, 1)
    assert world.sender.on_puback(mid(1), 0x00) == []
    reply = answer(1)
    assert world.sender.on_answer(reply) == [WriteInbox(A, reply)]


def test_undeliverable_answer_is_passed_to_the_sender_inbox(world):
    submit(world, 1)
    world.sender.on_puback(mid(1), 0x00)
    reply = answer(1, "undeliverable")
    assert world.sender.on_answer(reply) == [WriteInbox(A, reply)]


def test_no_matching_subscribers_is_device_offline(world):
    submit(world, 1)
    assert reasons(world.sender.on_puback(mid(1), 0x10)) == ["device-offline"]


def test_other_puback_code_is_rejected_with_the_code(world):
    submit(world, 1)
    actions = world.sender.on_puback(mid(1), 0x87)
    assert reasons(actions) == ["rejected"]
    assert "0x87" in inbox_writes(actions)[0].message["body"]["detail"]


def test_outcome_is_addressed_as_an_answer(world):
    submit(world, 1)
    outcome = inbox_writes(world.sender.on_puback(mid(1), 0x10))[0]
    assert outcome.agent == A
    assert outcome.message["from"] == ADDR_B
    assert outcome.message["to"] == ADDR_A
    assert outcome.message["reply_to"] == mid(1)


def test_puback_timeout_is_unknown_after_5_seconds(world):
    submit(world, 1)
    world.clock.now += 4.9
    assert world.sender.tick() == []
    world.clock.now += 0.1
    assert reasons(world.sender.tick()) == ["unknown"]


def test_puback_failure_reported_as_none_is_unknown(world):
    submit(world, 1)
    assert reasons(world.sender.on_puback(mid(1), None)) == ["unknown"]


def test_answer_timeout_is_unknown_10_seconds_after_the_puback(world):
    submit(world, 1)
    world.clock.now += 3
    world.sender.on_puback(mid(1), 0x00)
    world.clock.now += 9.9
    assert world.sender.tick() == []
    world.clock.now += 0.1
    assert reasons(world.sender.tick()) == ["unknown"]
    assert world.sender.next_deadline() is None


def test_next_deadline_follows_the_state(world):
    assert world.sender.next_deadline() is None
    submit(world, 1)
    assert world.sender.next_deadline() == 105.0
    world.clock.now += 2
    world.sender.on_puback(mid(1), 0x00)
    assert world.sender.next_deadline() == 112.0


def test_late_answer_after_unknown_is_dropped(world):
    submit(world, 1)
    world.sender.on_puback(mid(1), 0x00)
    world.clock.now += 10
    world.sender.tick()
    assert world.sender.on_answer(answer(1)) == []


def test_duplicate_answer_is_dropped(world):
    submit(world, 1)
    world.sender.on_puback(mid(1), 0x00)
    assert len(world.sender.on_answer(answer(1))) == 1
    assert world.sender.on_answer(answer(1)) == []


def test_answer_after_a_puback_outcome_is_dropped(world):
    submit(world, 1)
    world.sender.on_puback(mid(1), 0x10)
    assert world.sender.on_answer(answer(1)) == []


def test_answer_before_the_puback_counts_and_the_late_puback_is_ignored(world):
    submit(world, 1)
    reply = answer(1)
    assert world.sender.on_answer(reply) == [WriteInbox(A, reply)]
    assert world.sender.on_puback(mid(1), 0x00) == []


def test_forged_answer_is_dropped_and_the_real_one_still_counts(world):
    submit(world, 1)
    world.sender.on_puback(mid(1), 0x00)
    assert world.sender.on_answer(answer(1, sender=ADDR_C)) == []
    assert world.sender.on_answer(answer(1, target=f"{DEVICE}/{L}")) == []
    real = answer(1)
    assert world.sender.on_answer(real) == [WriteInbox(A, real)]


def test_answer_for_an_unknown_message_or_of_a_text_kind_is_dropped(world):
    assert world.sender.on_answer(answer(1)) == []
    submit(world, 1)
    not_an_answer = build_message(encode(9001), ADDR_B, ADDR_A, 1, "text", "x", mid(1))
    assert world.sender.on_answer(not_an_answer) == []
    assert world.sender.on_answer({"v": 1}) == []


def test_next_message_of_a_pair_waits_for_the_puback_only(world):
    first = submit(world, 1)
    second = submit(world, 2)
    assert len(first) == 2 and second == []
    after_puback = world.sender.on_puback(mid(1), 0x00)
    assert after_puback == [
        RemoveOutbox(A, mid(2)),
        Publish(
            f"agent-mesh/v1/msg/{OTHER}/{B}", encode_payload(text(2)), puback_for=mid(2)
        ),
    ]


def test_queued_messages_go_out_in_id_order(world):
    submit(world, 1)
    submit(world, 3)
    submit(world, 2)
    sent = [a.puback_for for a in world.sender.on_puback(mid(1), 0x00) if isinstance(a, Publish)]
    assert sent == [mid(2)]
    sent = [a.puback_for for a in world.sender.on_puback(mid(2), 0x00) if isinstance(a, Publish)]
    assert sent == [mid(3)]


def test_puback_timeout_releases_the_next_message(world):
    submit(world, 1)
    submit(world, 2)
    world.clock.now += 5
    actions = world.sender.tick()
    assert reasons(actions) == ["unknown"]
    assert [a.puback_for for a in actions if isinstance(a, Publish)] == [mid(2)]


def test_queued_message_found_offline_gets_its_outcome_and_the_pair_moves_on(world):
    submit(world, 1)
    submit(world, 2)
    submit(world, 3)
    world.liveness.devices.clear()
    actions = world.sender.on_puback(mid(1), 0x00)
    assert reasons(actions) == ["device-offline", "device-offline"]
    assert not [a for a in actions if isinstance(a, Publish)]


def test_independent_pairs_do_not_wait_for_each_other(world):
    submit(world, 1)
    other_target = submit(world, 2, target=ADDR_C)
    other_sender = submit(world, 3, sender=ADDR_L)
    assert any(isinstance(a, Publish) for a in other_target)
    assert any(isinstance(a, Publish) for a in other_sender)


def test_duplicate_submit_of_a_queued_or_pending_message_is_ignored(world):
    submit(world, 1)
    submit(world, 2)
    assert submit(world, 1, age=9) == []
    assert submit(world, 2, age=9) == []


def test_old_file_is_expired_and_never_published(world):
    actions = submit(world, 1, age=5.1)
    assert actions[0] == RemoveOutbox(A, mid(1))
    assert reasons(actions) == ["expired"]
    assert not [a for a in actions if isinstance(a, Publish)]


def test_file_exactly_5_seconds_old_is_still_sent(world):
    assert any(isinstance(a, Publish) for a in submit(world, 1, age=5.0))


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


def test_offline_device_is_reported_without_publishing(world):
    world.liveness.devices.clear()
    actions = submit(world, 1)
    assert actions[0] == RemoveOutbox(A, mid(1))
    assert reasons(actions) == ["device-offline"]
    assert not [a for a in actions if isinstance(a, Publish)]


def test_missing_agent_is_reported_without_publishing(world):
    world.liveness.remote_agents.discard((OTHER, B))
    actions = submit(world, 1)
    assert reasons(actions) == ["agent-not-found"]
    assert not [a for a in actions if isinstance(a, Publish)]


def test_local_target_is_delivered_without_mqtt(world):
    actions = submit(world, 1, target=ADDR_L)
    assert not [a for a in actions if isinstance(a, Publish)]
    assert actions[0] == RemoveOutbox(A, mid(1))
    writes = inbox_writes(actions)
    assert [w.agent for w in writes] == [L, A]
    assert writes[0].message == text(1, target=ADDR_L)
    assert writes[1].message["kind"] == "delivered"
    assert writes[1].message["from"] == ADDR_L
    assert writes[1].message["reply_to"] == mid(1)
    assert world.sender.next_deadline() is None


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


def test_read_to_a_remote_agent_is_published_once_untracked_and_removed(world):
    message = read(1)
    actions = submit_read(world, 1, message=message)
    assert actions == [
        RemoveOutbox(A, message["id"]),
        Publish(f"agent-mesh/v1/msg/{OTHER}/{B}", encode_payload(message)),
    ]
    assert actions[1].puback_for is None
    assert world.sender.next_deadline() is None


def test_read_does_not_wait_for_or_hold_up_text_of_the_same_pair(world):
    first = submit(world, 1)
    assert any(isinstance(a, Publish) for a in first)
    assert any(isinstance(a, Publish) for a in submit_read(world, 2))
    assert submit_read(world, 2, age=1) != []  # not remembered as pending


def test_read_to_an_offline_device_or_missing_agent_is_dropped_silently(world):
    world.liveness.remote_agents.discard((OTHER, B))
    assert submit_read(world, 1) == [RemoveOutbox(A, encode(7001))]
    world.liveness.remote_agents.add((OTHER, B))
    world.liveness.devices.clear()
    assert submit_read(world, 2) == [RemoveOutbox(A, encode(7002))]


def test_expired_read_is_dropped_without_an_outcome(world):
    assert submit_read(world, 1, age=5.1) == [RemoveOutbox(A, encode(7001))]
    assert submit_read(world, 2, target=ADDR_L, age=5.1) == [RemoveOutbox(A, encode(7002))]
    assert any(isinstance(a, Publish) for a in submit_read(world, 3, age=5.0))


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


def test_text_is_written_to_the_inbox_then_answered_over_mqtt(world):
    message = text(1, ADDR_B, ADDR_A)
    actions = world.receiver.handle(raw_text(1))
    assert actions[0] == WriteInbox(A, message)
    publish = actions[1]
    assert publish.topic == f"agent-mesh/v1/msg/{OTHER}/{B}"
    reply = decode_payload(publish.payload)
    assert (reply["kind"], reply["body"], reply["reply_to"]) == ("delivered", {}, mid(1))
    assert (reply["from"], reply["to"]) == (ADDR_A, ADDR_B)


def test_duplicate_is_re_answered_identically_and_not_delivered_again(world):
    first = world.receiver.handle(raw_text(1))
    second = world.receiver.handle(raw_text(1))
    assert second == [first[1]]


def test_duplicate_of_a_refused_message_gets_the_same_refusal(world):
    world.liveness.local_agents.discard(A)
    first = world.receiver.handle(raw_text(1))
    world.liveness.local_agents.add(A)
    second = world.receiver.handle(raw_text(1))
    assert second == first
    assert reasons(first) == [] and decode_payload(first[0].payload)["body"]["reason"] == (
        "agent-not-found"
    )


def test_dedupe_is_forgotten_after_24_hours(world):
    world.receiver.handle(raw_text(1))
    world.clock.now += DEDUPE_TTL_S - 1
    assert len(world.receiver.handle(raw_text(1))) == 1
    world.clock.now += 2
    assert len(world.receiver.handle(raw_text(1))) == 2


def padded(body_size, number=1):
    base = len(raw_text(number, body=""))
    return raw_text(number, body="x" * (body_size - base))


def test_message_is_too_large_at_65537_bytes_but_not_at_65536(world):
    assert len(padded(MAX_MSG_BYTES)) == MAX_MSG_BYTES
    assert [w for w in world.receiver.handle(padded(MAX_MSG_BYTES, 1)) if isinstance(w, WriteInbox)]
    actions = world.receiver.handle(padded(MAX_MSG_BYTES + 1, 2))
    assert not [a for a in actions if isinstance(a, WriteInbox)]
    assert decode_payload(actions[0].payload)["body"]["reason"] == "too-large"


def refused(actions):
    return [
        decode_payload(a.payload)["body"].get("reason")
        for a in actions
        if isinstance(a, Publish)
    ]


def test_the_11th_message_within_a_minute_is_rate_limited_and_it_recovers(world):
    for number in range(1, 11):
        actions = world.receiver.handle(raw_text(number))
        assert isinstance(actions[0], WriteInbox)
        world.clock.now += 1
    actions = world.receiver.handle(raw_text(11))
    assert refused(actions) == ["rate-limited"]
    assert not [a for a in actions if isinstance(a, WriteInbox)]
    # The first arrival was at 100; at 160 it leaves the window.
    world.clock.now = 159.9
    assert refused(world.receiver.handle(raw_text(12))) == ["rate-limited"]
    world.clock.now = 170.0
    assert isinstance(world.receiver.handle(raw_text(13))[0], WriteInbox)


def test_rate_limited_arrivals_keep_counting(world):
    for number in range(1, 12):
        world.receiver.handle(raw_text(number))
    # Arrivals 1-10 age out at 160, but the rate-limited 11th (at 100) does too: all at once.
    world.clock.now = 130
    assert refused(world.receiver.handle(raw_text(12))) == ["rate-limited"]
    world.clock.now = 159
    assert refused(world.receiver.handle(raw_text(13))) == ["rate-limited"]
    world.clock.now = 160
    assert isinstance(world.receiver.handle(raw_text(14))[0], WriteInbox)


def test_rate_limit_is_per_sender_and_target(world):
    for number in range(1, 12):
        world.receiver.handle(raw_text(number))
    assert isinstance(world.receiver.handle(raw_text(20, sender=ADDR_C))[0], WriteInbox)
    assert isinstance(world.receiver.handle(raw_text(21, target=ADDR_L))[0], WriteInbox)


def test_duplicates_do_not_count_toward_the_rate_limit(world):
    for _ in range(20):
        world.receiver.handle(raw_text(1))
    for number in range(2, 11):
        assert isinstance(world.receiver.handle(raw_text(number))[0], WriteInbox)


def test_missing_target_agent_is_answered_agent_not_found(world):
    world.liveness.local_agents.discard(A)
    actions = world.receiver.handle(raw_text(1))
    assert refused(actions) == ["agent-not-found"]
    assert not [a for a in actions if isinstance(a, WriteInbox)]


def test_answers_are_never_answered(world):
    delivered = encode_payload(answer(1, sender=ADDR_B, target=ADDR_A))
    undeliverable = encode_payload(answer(2, "undeliverable", sender=ADDR_B, target=ADDR_A))
    assert world.receiver.handle(delivered) == []
    assert world.receiver.handle(undeliverable) == []


def test_unknown_kinds_are_skipped(world):
    message = build_message(mid(1), ADDR_B, ADDR_A, 1, "ping", "x")
    assert world.receiver.handle(encode_payload(message)) == []


def test_garbage_and_messages_for_another_device_are_dropped(world):
    assert world.receiver.handle(b"not json") == []
    assert world.receiver.handle(raw_text(1, target=ADDR_C)) == []
    assert world.receiver.handle(b'{"v": 1}') == []



@pytest.mark.parametrize("content", [[], "text", 7, True])
def test_outbox_file_that_is_not_an_object_is_removed(world, content):
    assert world.sender.submit(A, mid(1), content, 0.0) == [RemoveOutbox(A, mid(1))]


# Read receipts, receiver side


def raw_read(number, sender=ADDR_B, target=ADDR_A):
    return encode_payload(read(number, sender, target))


def test_read_is_written_to_the_inbox_and_never_answered(world):
    assert world.receiver.handle(raw_read(1)) == [WriteInbox(A, read(1, ADDR_B, ADDR_A))]


def test_read_for_an_agent_that_is_not_alive_is_dropped(world):
    world.liveness.local_agents.discard(A)
    assert world.receiver.handle(raw_read(1)) == []


def test_duplicate_read_is_dropped_until_the_dedupe_expires(world):
    assert len(world.receiver.handle(raw_read(1))) == 1
    assert world.receiver.handle(raw_read(1)) == []
    world.clock.now += DEDUPE_TTL_S + 1
    assert len(world.receiver.handle(raw_read(1))) == 1


def test_read_dropped_for_a_dead_agent_is_not_remembered(world):
    world.liveness.local_agents.discard(A)
    world.receiver.handle(raw_read(1))
    world.liveness.local_agents.add(A)
    assert len(world.receiver.handle(raw_read(1))) == 1


def test_read_is_not_rate_limited_and_does_not_touch_the_text_answer_cache(world):
    for number in range(1, 15):
        assert len(world.receiver.handle(raw_read(number))) == 1
    # A text with the same ID as a receipt still gets delivered and answered.
    actions = world.receiver.handle(raw_text(1))
    assert actions[0] == WriteInbox(A, text(1, ADDR_B, ADDR_A))
    assert len(actions) == 2
