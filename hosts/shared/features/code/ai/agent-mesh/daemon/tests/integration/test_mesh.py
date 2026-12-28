"""Two real P2P HTTP daemons over 127.0.0.1: the scenarios of the protocol, end to end."""

import time

from conftest import new_ulid, text_message, wait_for


def reason_of(answer: dict) -> str:
    assert answer["kind"] == "undeliverable", answer
    return answer["body"]["reason"]


# Agents: join, state, leave, crash, hang.


def test_join_state_and_leave_are_mirrored(mesh, timing):
    a, b = mesh.pair()
    agent = mesh.agent(a)

    took = wait_for(lambda: b.mirrored("test-a", agent.agent_id), 3, "join on the peer")
    timing("join mirrored", took)
    assert took < 1.5
    assert b.mirrored("test-a", agent.agent_id)["state"] == "idle"

    agent.set_state("busy")
    took = wait_for(
        lambda: (b.mirrored("test-a", agent.agent_id) or {}).get("state") == "busy",
        3,
        "state on the peer",
    )
    timing("state mirrored", took)
    assert took < 1.5

    agent.set_state("ended")
    took = wait_for(lambda: b.mirrored("test-a", agent.agent_id) is None, 3, "leave on the peer")
    timing("leave mirrored", took)
    assert took < 1.5
    wait_for(lambda: not agent.path.exists(), 3, "the ended record to be removed")


def test_crashed_agent_is_gone_on_the_peer(mesh, timing):
    a, b = mesh.pair()
    agent = mesh.agent(a)
    wait_for(lambda: b.mirrored("test-a", agent.agent_id), 3, "join on the peer")

    agent.crash()
    took = wait_for(lambda: b.mirrored("test-a", agent.agent_id) is None, 5, "crash on the peer")
    timing("crash seen by the peer", took)
    assert took < 3


def test_hung_agent_is_dropped_and_comes_back_on_refresh(mesh, timing):
    a, b = mesh.pair()
    agent = mesh.agent(a)
    wait_for(lambda: b.mirrored("test-a", agent.agent_id), 3, "join on the peer")

    agent.pause_refresh()
    last_refresh = agent.last_refresh_at
    wait_for(lambda: b.mirrored("test-a", agent.agent_id) is None, 25, "the hang on the peer")
    dropped_after = time.monotonic() - last_refresh
    timing("hang seen by the peer (from last refresh)", dropped_after)
    assert 14.5 <= dropped_after <= 18
    assert agent.path.exists(), "a hung agent keeps its files"

    agent.resume_refresh()
    took = wait_for(lambda: b.mirrored("test-a", agent.agent_id), 3, "the agent back on the peer")
    timing("rejoin after a hang", took)
    assert took < 1.5


# Messages.


def test_message_is_delivered_and_the_outcome_reaches_the_sender(mesh, timing):
    a, b = mesh.pair()
    sender, target = mesh.agent(a), mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 3, "target on the sender's device")

    started = time.monotonic()
    message_id = a.send_text(sender.agent_id, target.address, "is the build done?")
    wait_for(lambda: a.answer_to(sender.agent_id, message_id), 5, "the outcome")
    timing("message delivered", time.monotonic() - started)

    assert a.answer_to(sender.agent_id, message_id)["kind"] == "delivered"
    received = b.inbox(target.agent_id)
    assert [m["id"] for m in received] == [message_id]
    assert received[0]["body"] == "is the build done?"
    assert received[0]["from"] == sender.address


def test_read_receipt_is_delivered_without_answer(mesh):
    a, b = mesh.pair()
    sender, target = mesh.agent(a), mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 3, "target on the sender's device")

    receipt_id = a.send_read(sender.agent_id, target.address, new_ulid())
    wait_for(
        lambda: any(m["id"] == receipt_id for m in b.inbox(target.agent_id)),
        5,
        "read receipt in target inbox",
    )
    time.sleep(0.5)
    assert a.inbox(sender.agent_id) == []


def test_unknown_agent_is_not_found(mesh):
    a, b = mesh.pair()
    sender = mesh.agent(a)

    message_id = a.send_text(sender.agent_id, f"test-b/{new_ulid()}")
    wait_for(lambda: a.answer_to(sender.agent_id, message_id), 5, "the outcome")
    assert reason_of(a.answer_to(sender.agent_id, message_id)) == "agent-not-found"


def test_target_daemon_answers_agent_not_found_over_http(mesh):
    _, b = mesh.pair()
    message_id = new_ulid()
    target = f"test-b/{new_ulid()}"
    status, answer = b.post_http(
        f"msg/{target}", text_message(message_id, f"test-z/{new_ulid()}", target)
    )
    assert status == 200
    assert reason_of(answer) == "agent-not-found"


def test_message_to_a_killed_device_is_device_offline(mesh, timing):
    a, b = mesh.pair()
    sender, target = mesh.agent(a), mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 3, "target on the sender's device")

    b.kill()
    took = wait_for(
        lambda: a.device_alive("test-b") is False,
        5,
        "ECONNREFUSED to mark the device offline",
    )
    timing("offline seen after SIGKILL", took)
    assert took < 3

    message_id = a.send_text(sender.agent_id, target.address)
    wait_for(lambda: a.answer_to(sender.agent_id, message_id), 5, "the outcome")
    assert reason_of(a.answer_to(sender.agent_id, message_id)) == "device-offline"


def test_duplicate_message_is_delivered_once_and_answered_twice(mesh):
    a, b = mesh.pair()
    target = mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 3, "the agent to join")

    message_id = new_ulid()
    message = text_message(message_id, f"test-z/{new_ulid()}", target.address)
    status1, first = b.post_http(f"msg/{target.address}", message)
    status2, second = b.post_http(f"msg/{target.address}", message)

    assert status1 == 200 and status2 == 200
    assert first == second
    assert first["kind"] == "delivered"
    assert [m["id"] for m in b.inbox(target.agent_id)] == [message_id]


def test_eleventh_message_in_a_minute_is_rate_limited(mesh):
    a, b = mesh.pair()
    sender, target = mesh.agent(a), mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 3, "target on the sender's device")

    ids = [a.send_text(sender.agent_id, target.address, f"n{i}") for i in range(11)]
    wait_for(lambda: all(a.answer_to(sender.agent_id, i) for i in ids), 10, "all outcomes")

    assert [a.answer_to(sender.agent_id, i)["kind"] for i in ids[:10]] == ["delivered"] * 10
    assert reason_of(a.answer_to(sender.agent_id, ids[10])) == "rate-limited"
    assert len(b.inbox(target.agent_id)) == 10


# Daemons: lock, clean stop, peer restart.


def test_second_daemon_on_the_same_directory_exits(mesh):
    a, _ = mesh.pair()
    again = mesh.daemon("test-a", port=a.port, peers=a.peers, name="test-a")
    assert again.wait_exit(10) == 0
    assert a.running()
    assert a.daemon_json()["connected"] is True


def test_clean_stop_sends_leave_and_peer_marks_offline(mesh, timing):
    a, b = mesh.pair()
    started = time.monotonic()
    a.terminate()
    assert a.wait_exit(10) == 0
    timing("clean stop", time.monotonic() - started)

    wait_for(lambda: b.device_alive("test-a") is False, 3, "test-b to see test-a gone")


def test_peer_restart_recovers_without_resending_stale_messages(mesh, timing):
    a, b = mesh.pair()
    sender, target = mesh.agent(a), mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 3, "target on the sender's device")

    b.kill()
    wait_for(lambda: a.device_alive("test-b") is False, 5, "test-a to notice test-b is down")
    outage_id = a.send_text(sender.agent_id, target.address, "sent while peer is down")
    wait_for(lambda: a.answer_to(sender.agent_id, outage_id), 5, "the outage outcome")
    assert reason_of(a.answer_to(sender.agent_id, outage_id)) == "device-offline"

    started = time.monotonic()
    b.start()
    wait_for(
        lambda: a.device_alive("test-b") and b.device_alive("test-a"),
        10,
        "both daemons to reconnect",
    )
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 10, "the mesh to recover")
    timing("mesh recovered after peer restart", time.monotonic() - started)

    message_id = a.send_text(sender.agent_id, target.address, "after the restart")
    wait_for(lambda: a.answer_to(sender.agent_id, message_id), 5, "the outcome")
    assert a.answer_to(sender.agent_id, message_id)["kind"] == "delivered"
    assert [m["id"] for m in b.inbox(target.agent_id)] == [message_id]
