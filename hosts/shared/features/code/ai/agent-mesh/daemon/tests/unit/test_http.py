import http.client
import json
import queue
import socket
import threading
import time
from pathlib import Path

import pytest

from agent_mesh import wire
from agent_mesh.config import Config, Peer
from agent_mesh.delivery import FAIL_CONNECT, FAIL_HTTP_STATUS
from agent_mesh.http import (
    BEAT_CAP_BYTES,
    MSG_CAP_BYTES,
    STATE_CAP_BYTES,
    HttpMessageReceived,
    HttpMsgAnswer,
    HttpMsgFailure,
    HttpStateReceived,
    HttpTransport,
    LeaveDone,
    PeerRefused,
    _MeshHTTPServer,
    _PeerWorker,
    is_allowed_ip,
)
from agent_mesh.ulid import encode

SELF = "dev-a"
OTHER = "dev-b"
A = encode(1)
B = encode(2)
RUN = encode(100)
MID = encode(200)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def make_config(device=SELF, peers=(), port=0, directory=Path("/tmp")):
    return Config(device=device, bind="127.0.0.1", port=port, peers=tuple(peers), directory=directory, log_level="DEBUG")


def post(port: int, path: str, body: bytes, method: str = "POST") -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        try:
            conn.request(
                method,
                path,
                body=body if method == "POST" else None,
                headers={"Content-Type": "application/json", "Content-Length": str(len(body))} if method == "POST" else {},
            )
        except (BrokenPipeError, ConnectionResetError):
            pass
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def drain_events(q: queue.SimpleQueue, timeout: float = 2.0, predicate=None):
    deadline = time.monotonic() + timeout
    events = []
    while time.monotonic() < deadline:
        remaining = max(0.01, deadline - time.monotonic())
        try:
            ev = q.get(timeout=min(0.05, remaining))
            events.append(ev)
            if predicate and predicate(events):
                return events
        except queue.Empty:
            if predicate is None and events:
                return events
    return events


# IP allowlist tests.


@pytest.mark.parametrize(
    "ip",
    [
        "100.64.0.1",
        "100.127.255.254",
        "fd7a:115c:a1e0::1",
        "fd7a:115c:a1e0:ffff::1",
        "127.0.0.1",
        "127.1.2.3",
        "::1",
        "::ffff:100.100.1.2",
        "::ffff:127.0.0.1",
    ],
)
def test_ip_allowlist_accepts_tailscale_and_loopback(ip):
    assert is_allowed_ip(ip)


@pytest.mark.parametrize(
    "ip",
    [
        "192.168.1.5",
        "10.0.0.2",
        "172.16.0.1",
        "8.8.8.8",
        "100.128.0.1",
        "2001:db8::1",
        "fe80::1",
        "::ffff:192.168.1.5",
        "::ffff:10.0.0.2",
        "not-an-ip",
    ],
)
def test_ip_allowlist_rejects_other_addresses(ip):
    assert not is_allowed_ip(ip)


def test_verify_request_checks_client_ip(tmp_path):
    events = queue.SimpleQueue()
    transport = HttpTransport(make_config(directory=tmp_path), events.put)
    transport.start()
    try:
        server: _MeshHTTPServer = transport._server
        assert server.verify_request(None, ("100.64.0.1", 12345)) is True
        assert server.verify_request(None, ("::ffff:100.100.1.2", 12345)) is True
        assert server.verify_request(None, ("127.0.0.1", 12345)) is True
        assert server.verify_request(None, ("fd7a:115c:a1e0::1", 12345)) is True
        assert server.verify_request(None, ("192.168.1.5", 12345)) is False
        assert server.verify_request(None, ("10.0.0.2", 12345)) is False
    finally:
        transport.close()


# HTTP server routing, methods, caps, and responses.


def test_methods_and_unknown_paths(tmp_path):
    events = queue.SimpleQueue()
    transport = HttpTransport(make_config(directory=tmp_path), events.put)
    transport.start()
    try:
        for method in ("GET", "PUT", "DELETE", "PATCH"):
            status, _ = post(transport.port, f"/agent-mesh/v1/hello/{OTHER}", b"", method=method)
            assert status == 405

        status, _ = post(transport.port, "/unknown/path", b"{}")
        assert status == 404

        # Message addressed to another device -> 404
        status, _ = post(transport.port, f"/agent-mesh/v1/msg/{OTHER}/{B}", b"{}")
        assert status == 404
    finally:
        transport.close()


def test_state_endpoints_and_validation(tmp_path):
    events = queue.SimpleQueue()
    transport = HttpTransport(make_config(directory=tmp_path), events.put)
    transport.start()
    try:
        hello_body = wire.encode_payload(wire.build_hello(RUN))
        status, body = post(transport.port, f"/agent-mesh/v1/hello/{OTHER}", hello_body)
        assert status == 204 and body == b""

        got = drain_events(events, predicate=lambda evs: len(evs) == 1)
        assert len(got) == 1 and isinstance(got[0], HttpStateReceived)
        assert got[0].topic == wire.Topic(wire.HELLO, OTHER)

        # Invalid payload -> 400
        status, _ = post(transport.port, f"/agent-mesh/v1/hello/{OTHER}", b"not-json")
        assert status == 400
        status, _ = post(transport.port, f"/agent-mesh/v1/hello/{OTHER}", b'{"v":1}')
        assert status == 400

        # Exceeding state cap -> 413
        status, _ = post(transport.port, f"/agent-mesh/v1/hello/{OTHER}", b"x" * (STATE_CAP_BYTES + 1))
        assert status == 413

        # Beat cap allows up to 1 MiB, rejects > 1 MiB
        status, _ = post(transport.port, f"/agent-mesh/v1/beat/{OTHER}", b"x" * (BEAT_CAP_BYTES + 1))
        assert status == 413
    finally:
        transport.close()


def test_msg_endpoint_returns_200_for_text_204_for_read_and_413_over_256k(tmp_path):
    events = queue.SimpleQueue()
    transport = HttpTransport(make_config(directory=tmp_path), events.put)
    transport.start()

    def responder():
        while True:
            ev = events.get()
            if ev is None:
                return
            if isinstance(ev, HttpMessageReceived):
                msg = wire.decode_payload(ev.raw)
                if msg["kind"] == wire.READ:
                    ev.future.set_result(None)
                elif wire.is_too_large(ev.raw):
                    ans = wire.build_message(
                        encode(900), msg["to"], msg["from"], 1, wire.UNDELIVERABLE, {"reason": "too-large"}, msg["id"]
                    )
                    ev.future.set_result(ans)
                else:
                    ans = wire.build_message(
                        encode(901), msg["to"], msg["from"], 1, wire.DELIVERED, {}, msg["id"]
                    )
                    ev.future.set_result(ans)

    t = threading.Thread(target=responder, daemon=True)
    t.start()
    try:
        # Normal text -> 200 with delivered answer
        msg = wire.build_message(MID, f"{OTHER}/{B}", f"{SELF}/{A}", 1, wire.TEXT, "hello")
        status, body = post(transport.port, f"/agent-mesh/v1/msg/{SELF}/{A}", wire.encode_payload(msg))
        assert status == 200
        assert json.loads(body)["kind"] == wire.DELIVERED

        # 64 KiB < size <= 256 KiB -> 200 with undeliverable too-large
        big_msg = wire.build_message(encode(201), f"{OTHER}/{B}", f"{SELF}/{A}", 1, wire.TEXT, "x" * 70_000)
        status, body = post(transport.port, f"/agent-mesh/v1/msg/{SELF}/{A}", wire.encode_payload(big_msg))
        assert status == 200
        assert json.loads(body)["body"]["reason"] == "too-large"

        # > 256 KiB -> 413 HTTP rejection
        huge_msg = wire.build_message(encode(202), f"{OTHER}/{B}", f"{SELF}/{A}", 1, wire.TEXT, "x" * (MSG_CAP_BYTES + 100))
        status, _ = post(transport.port, f"/agent-mesh/v1/msg/{SELF}/{A}", wire.encode_payload(huge_msg))
        assert status == 413

        # Read receipt -> 204
        receipt = wire.build_message(encode(203), f"{OTHER}/{B}", f"{SELF}/{A}", 1, wire.READ, {}, MID)
        status, body = post(transport.port, f"/agent-mesh/v1/msg/{SELF}/{A}", wire.encode_payload(receipt))
        assert status == 204 and body == b""

        # Invalid message -> 400
        status, _ = post(transport.port, f"/agent-mesh/v1/msg/{SELF}/{A}", b'{"v":1}')
        assert status == 400
    finally:
        events.put(None)
        t.join(timeout=2.0)
        transport.close()


# Outbound worker backoff, coalescing, and ECONNREFUSED fast offline.


def test_econnrefused_emits_peer_refused_and_backs_off(tmp_path):
    closed_port = free_port()
    events = queue.SimpleQueue()
    cfg = make_config(peers=[Peer(OTHER, "127.0.0.1", closed_port)], directory=tmp_path)
    transport = HttpTransport(cfg, events.put)
    transport.start()
    try:
        transport.push_hello(f"/agent-mesh/v1/hello/{SELF}", wire.encode_payload(wire.build_hello(RUN)))
        got = drain_events(events, timeout=2.0, predicate=lambda evs: any(isinstance(e, PeerRefused) for e in evs))
        assert PeerRefused(OTHER) in got

        # Worker is now in backoff; resetting backoff via valid inbound request clears it immediately.
        worker = transport._workers[OTHER]
        assert worker._backoff_index >= 1
        assert worker._backoff_until > time.monotonic()

        status, _ = post(transport.port, f"/agent-mesh/v1/hello/{OTHER}", wire.encode_payload(wire.build_hello(RUN)))
        assert status == 204
        assert worker._backoff_index == 0
        assert worker._backoff_until == 0.0
    finally:
        transport.close()


def test_beat_supersedes_queued_events_during_backoff():
    peer = Peer(OTHER, "127.0.0.1", free_port())
    worker = _PeerWorker(peer, lambda _: None)
    worker.enqueue_event(f"/agent-mesh/v1/join/{SELF}/{A}", b"{}")
    worker.enqueue_event(f"/agent-mesh/v1/state/{SELF}/{A}", b"{}")
    assert len(worker._pending_events) == 2
    worker.enqueue_beat(f"/agent-mesh/v1/beat/{SELF}", b'{"beat":1}')
    assert worker._pending_events == []
    assert worker._pending_beat == (f"/agent-mesh/v1/beat/{SELF}", b'{"beat":1}')


def test_outbound_message_delivery_results(tmp_path):
    # Target server
    target_events = queue.SimpleQueue()
    target = HttpTransport(make_config(device=OTHER, directory=tmp_path / "b"), target_events.put)
    target.start()

    def target_responder():
        while True:
            ev = target_events.get()
            if ev is None:
                return
            if isinstance(ev, HttpMessageReceived):
                msg = wire.decode_payload(ev.raw)
                ans = wire.build_message(encode(999), msg["to"], msg["from"], 1, wire.DELIVERED, {}, msg["id"])
                ev.future.set_result(ans)

    t = threading.Thread(target=target_responder, daemon=True)
    t.start()

    closed_port = free_port()
    sender_events = queue.SimpleQueue()
    sender = HttpTransport(
        make_config(
            device=SELF,
            peers=[Peer(OTHER, "127.0.0.1", target.port), Peer("offline-peer", "127.0.0.1", closed_port)],
            directory=tmp_path / "a",
        ),
        sender_events.put,
    )
    sender.start()
    try:
        # 1. Normal 200 OK answer
        msg = wire.build_message(MID, f"{SELF}/{A}", f"{OTHER}/{B}", 1, wire.TEXT, "hi")
        sender.send_message(OTHER, f"/agent-mesh/v1/msg/{OTHER}/{B}", wire.encode_payload(msg), message_id=MID)
        got = drain_events(sender_events, predicate=lambda evs: any(isinstance(e, HttpMsgAnswer) for e in evs))
        answers = [e for e in got if isinstance(e, HttpMsgAnswer)]
        assert len(answers) == 1 and answers[0].message_id == MID
        assert json.loads(answers[0].raw_body)["kind"] == wire.DELIVERED

        # 2. > 256 KiB -> 413 HttpMsgFailure
        huge_id = encode(205)
        huge_msg = wire.build_message(huge_id, f"{SELF}/{A}", f"{OTHER}/{B}", 1, wire.TEXT, "x" * (MSG_CAP_BYTES + 100))
        sender.send_message(OTHER, f"/agent-mesh/v1/msg/{OTHER}/{B}", wire.encode_payload(huge_msg), message_id=huge_id)
        got = drain_events(sender_events, predicate=lambda evs: any(isinstance(e, HttpMsgFailure) for e in evs))
        failures = [e for e in got if isinstance(e, HttpMsgFailure)]
        assert failures[-1].kind == FAIL_HTTP_STATUS and failures[-1].status == 413

        # 3. Connection refused -> PeerRefused + FAIL_CONNECT
        off_id = encode(206)
        off_msg = wire.build_message(off_id, f"{SELF}/{A}", f"offline-peer/{B}", 1, wire.TEXT, "hi")
        sender.send_message("offline-peer", f"/agent-mesh/v1/msg/offline-peer/{B}", wire.encode_payload(off_msg), message_id=off_id)
        got = drain_events(
            sender_events,
            predicate=lambda evs: any(isinstance(e, PeerRefused) for e in evs)
            and any(isinstance(e, HttpMsgFailure) and e.message_id == off_id for e in evs),
        )
        assert PeerRefused("offline-peer") in got
        assert any(isinstance(e, HttpMsgFailure) and e.kind == FAIL_CONNECT for e in got)

        # 4. push_leave completes and posts LeaveDone
        sender.push_leave(f"/agent-mesh/v1/leave/{SELF}", wire.encode_payload(wire.build_leave(RUN, 1)), [OTHER])
        got = drain_events(sender_events, predicate=lambda evs: any(isinstance(e, LeaveDone) for e in evs))
        assert LeaveDone() in got
    finally:
        target_events.put(None)
        t.join(timeout=2.0)
        sender.close()
        target.close()
