"""Two real daemons against a local mosquitto: the scenarios of the protocol, end to end."""

import os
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
        lambda: (b.mirrored("test-a", agent.agent_id) or {}).get("state") == "busy", 3, "state on the peer"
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


def test_unknown_agent_is_not_found(mesh):
    a, b = mesh.pair()
    sender = mesh.agent(a)

    message_id = a.send_text(sender.agent_id, f"test-b/{new_ulid()}")
    wait_for(lambda: a.answer_to(sender.agent_id, message_id), 5, "the outcome")
    assert reason_of(a.answer_to(sender.agent_id, message_id)) == "agent-not-found"


def test_target_daemon_answers_agent_not_found_over_mqtt(mesh):
    a, b = mesh.pair()
    client = mesh.client()
    raw_agent = new_ulid()
    client.subscribe(f"msg/test-z/{raw_agent}")

    message_id = new_ulid()
    target = f"test-b/{new_ulid()}"
    client.publish(
        f"msg/{target}", text_message(message_id, f"test-z/{raw_agent}", target)
    )
    wait_for(lambda: client.received(f"msg/test-z/{raw_agent}"), 5, "an answer")
    assert reason_of(client.received("msg/")[0]) == "agent-not-found"


def test_message_to_a_killed_device_is_device_offline(mesh, timing):
    a, b = mesh.pair()
    sender, target = mesh.agent(a), mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 3, "target on the sender's device")

    b.kill()
    took = wait_for(lambda: a.device_alive("test-b") is False, 5, "the Will to mark the device offline")
    timing("Will seen after SIGKILL", took)
    assert took < 3

    message_id = a.send_text(sender.agent_id, target.address)
    wait_for(lambda: a.answer_to(sender.agent_id, message_id), 5, "the outcome")
    assert reason_of(a.answer_to(sender.agent_id, message_id)) == "device-offline"


def test_puback_without_subscribers_is_device_offline(mesh, timing):
    a, _ = mesh.pair()
    sender = mesh.agent(a)
    client = mesh.client()
    # A device with agents but no daemon subscribed to its `msg/` topic: only its heartbeat is faked.
    ghost_agent = new_ulid()
    ghost_record = {
        "v": 1,
        "client_type": "claude-code",
        "device": "test-z",
        "agent_id": ghost_agent,
        "session_id": "s",
        "started_at": int(time.time() * 1000),
        "name": "ghost",
        "state": "idle",
        "pid": os.getpid(),
        "updated_at": int(time.time() * 1000),
    }
    client.publish(
        "beat/test-z",
        {"v": 1, "device": "test-z", "run": new_ulid(), "seq": 1, "agents": [ghost_record]},
        qos=0,
    )
    wait_for(lambda: a.mirrored("test-z", ghost_agent), 3, "the ghost agent on the sender's device")

    started = time.monotonic()
    message_id = a.send_text(sender.agent_id, f"test-z/{ghost_agent}")
    wait_for(lambda: a.answer_to(sender.agent_id, message_id), 5, "the outcome")
    timing("PUBACK 0x10 to device-offline", time.monotonic() - started)

    answer = a.answer_to(sender.agent_id, message_id)
    assert reason_of(answer) == "device-offline"
    assert answer["body"]["detail"] == "no matching subscribers"


def test_duplicate_message_is_delivered_once_and_answered_twice(mesh):
    a, b = mesh.pair()
    target = mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 3, "the agent to join")
    client = mesh.client()
    raw_agent = new_ulid()
    client.subscribe(f"msg/test-z/{raw_agent}")

    message_id = new_ulid()
    message = text_message(message_id, f"test-z/{raw_agent}", target.address)
    client.publish(f"msg/{target.address}", message)
    client.publish(f"msg/{target.address}", message)

    wait_for(lambda: len(client.received(f"msg/test-z/{raw_agent}")) == 2, 5, "two answers")
    first, second = client.received("msg/")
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


# Daemons: takeover, lock, stop, broker restart.


def test_second_daemon_of_a_device_takes_over(mesh, timing):
    a, b = mesh.pair()
    agent = mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", agent.agent_id), 3, "the agent on test-a")

    started = time.monotonic()
    newer = mesh.daemon("test-a", name="test-a-newer")
    assert a.wait_exit(10) == 0
    assert "(0x8E)" in a.log_path.read_text(), "the daemon must exit because of the takeover"
    timing("takeover: first daemon exits", time.monotonic() - started)

    newer.wait_connected()
    time.sleep(7)  # longer than the longest reconnect backoff
    assert not a.running()
    assert newer.running()
    wait_for(lambda: newer.mirrored("test-b", agent.agent_id), 10, "the new daemon to mirror test-b")
    wait_for(lambda: b.device_alive("test-a"), 10, "test-b to see test-a alive")


def test_second_daemon_on_the_same_directory_exits(mesh):
    a, _ = mesh.pair()
    again = mesh.daemon("test-a", name="test-a")  # same device and directory
    assert again.wait_exit(10) == 0
    assert a.running()
    assert a.daemon_json()["connected"] is True


def test_clean_stop_sends_leave_with_seq_and_no_will(mesh, timing):
    a, b = mesh.pair()
    client = mesh.client()
    client.subscribe("leave/+")
    wait_for(lambda: a.daemon_json(), 3, "daemon.json")
    run = a.daemon_json()["run"]

    started = time.monotonic()
    a.terminate()
    assert a.wait_exit(10) == 0
    timing("clean stop", time.monotonic() - started)

    wait_for(lambda: client.received("leave/test-a"), 3, "the leave")
    time.sleep(1.5)  # a Will would follow the disconnect at once
    leaves = client.received("leave/test-a")
    assert len(leaves) == 1
    assert leaves[0]["run"] == run
    assert isinstance(leaves[0]["seq"], int)
    wait_for(lambda: b.device_alive("test-a") is False, 3, "test-b to see test-a gone")


def test_broker_restart_reconnects_without_resending_stale_messages(mesh, timing):
    a, b = mesh.pair()
    sender, target = mesh.agent(a), mesh.agent(b)
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 3, "target on the sender's device")

    mesh.broker.stop()
    wait_for(lambda: a.daemon_json()["connected"] is False, 10, "test-a to notice the outage")
    outage_id = a.send_text(sender.agent_id, target.address, "sent while the broker is down")
    wait_for(lambda: a.answer_to(sender.agent_id, outage_id), 5, "the outage outcome")
    assert reason_of(a.answer_to(sender.agent_id, outage_id)) == "device-offline"

    mesh.broker.start()
    watcher = mesh.client()
    watcher.subscribe("msg/#")  # only on this local broker: it makes every msg/ publish observable
    started = time.monotonic()
    wait_for(lambda: a.daemon_json()["connected"] and b.daemon_json()["connected"], 20, "both daemons to reconnect")
    wait_for(lambda: a.mirrored("test-b", target.agent_id), 20, "the mesh to recover")
    timing("mesh recovered after a broker restart", time.monotonic() - started)

    message_id = a.send_text(sender.agent_id, target.address, "after the restart")
    wait_for(lambda: a.answer_to(sender.agent_id, message_id), 5, "the outcome")
    assert a.answer_to(sender.agent_id, message_id)["kind"] == "delivered"

    texts = [m["id"] for m in watcher.received("msg/") if m["kind"] == "text"]
    assert texts == [message_id], "only the message sent after the restart may be on the broker"
    assert [m["id"] for m in b.inbox(target.agent_id)] == [message_id]
