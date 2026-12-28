"""P2P HTTP/1.1 transport: inbound server with Tailscale/loopback IP allowlist, per-peer
coalescing state workers, and a separate message delivery pool.

All HTTP threads only post events to `sink` (a thread-safe queue put); the engine thread
owns all state, views, delivery state machines, and mirror file I/O.
"""

import concurrent.futures
import http.client
import ipaddress
import logging
import socket
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Iterable, Optional

from . import wire
from .config import (
    CONNECT_TIMEOUT_S,
    MSG_CONNECT_TIMEOUT_S,
    MSG_READ_TIMEOUT_S,
    PEER_BACKOFF_S,
    Config,
    Peer,
)
from .delivery import FAIL_AFTER_SEND, FAIL_CONNECT, FAIL_HTTP_STATUS

log = logging.getLogger(__name__)

SERVER_SOCKET_TIMEOUT_S = 5.0
STATE_CAP_BYTES = 64 * 1024
BEAT_CAP_BYTES = 1024 * 1024
MSG_CAP_BYTES = 256 * 1024
MSG_HANDLER_WAIT_S = 5.0
MSG_POOL_WORKERS = 8

_ALLOWED_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)

_CAPS_BY_KIND = {
    wire.HELLO: STATE_CAP_BYTES,
    wire.BEAT: BEAT_CAP_BYTES,
    wire.LEAVE_DEVICE: STATE_CAP_BYTES,
    wire.JOIN: STATE_CAP_BYTES,
    wire.STATE: STATE_CAP_BYTES,
    wire.LEAVE_AGENT: STATE_CAP_BYTES,
    wire.MSG: MSG_CAP_BYTES,
}


# Events posted from HTTP threads to the Engine.


@dataclass(frozen=True)
class HttpStateReceived:
    """A validated state-plane request arrived from another device."""

    topic: wire.Topic
    payload: dict


@dataclass(frozen=True)
class HttpMessageReceived:
    """A validated `msg/<self>/<agent>` request arrived; engine resolves `future` with `answer_or_none`."""

    topic: wire.Topic
    raw: bytes
    future: concurrent.futures.Future


@dataclass(frozen=True)
class HttpMsgAnswer:
    """A 200 OK HTTP response arrived for an outbound `text` message."""

    message_id: str
    raw_body: bytes


@dataclass(frozen=True)
class HttpMsgFailure:
    """An outbound `text` message failed at connect, HTTP status, or read phase."""

    message_id: str
    kind: str
    status: Optional[int] = None
    detail: Optional[str] = None


@dataclass(frozen=True)
class PeerRefused:
    """An outbound connection to `device` received ECONNREFUSED."""

    device: str


@dataclass(frozen=True)
class LeaveDone:
    """All clean-stop `leave/<self>` pushes to alive peers have finished."""


def is_allowed_ip(host: str) -> bool:
    """Whether `host` is in the Tailscale CGNAT/ULA or loopback allowlist."""
    try:
        # Strip IPv6 zone ID if present (e.g. fe80::1%en0).
        addr = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr in network for network in _ALLOWED_NETWORKS)


def _validate_state_payload(topic: wire.Topic, payload: dict) -> None:
    if topic.kind == wire.HELLO:
        wire.validate_hello(payload)
    elif topic.kind == wire.BEAT:
        wire.validate_beat(payload, topic.device)
    elif topic.kind == wire.LEAVE_DEVICE:
        wire.validate_device_leave(payload)
    elif topic.kind in (wire.JOIN, wire.STATE):
        wire.validate_agent_event(payload, topic.device, topic.agent)
    elif topic.kind == wire.LEAVE_AGENT:
        wire.validate_agent_leave(payload)


class _MeshHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        transport: "HttpTransport",
    ) -> None:
        if ":" in server_address[0]:
            self.address_family = socket.AF_INET6
        self.transport = transport
        super().__init__(server_address, handler_class)

    def verify_request(self, request, client_address) -> bool:
        host = client_address[0] if client_address else ""
        if not is_allowed_ip(host):
            log.debug("rejecting connection from disallowed IP %s", host)
            return False
        return True


class _MeshRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = SERVER_SOCKET_TIMEOUT_S

    def log_message(self, format: str, *args) -> None:
        log.debug("http %s - " + format, self.address_string(), *args)

    def _send_empty(self, status: int, headers: Optional[dict[str, str]] = None, close: bool = False) -> None:
        if close:
            self.close_connection = True
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", "0")
        if close:
            self.send_header("Connection", "close")
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()

    def _send_json(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _method_not_allowed(self) -> None:
        self._send_empty(405, headers={"Allow": "POST"})

    do_GET = _method_not_allowed
    do_HEAD = _method_not_allowed
    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_OPTIONS = _method_not_allowed
    do_TRACE = _method_not_allowed

    def do_POST(self) -> None:
        transport: HttpTransport = self.server.transport  # type: ignore[attr-defined]
        try:
            topic = wire.parse_path(self.path)
        except wire.WireError:
            self._send_empty(404)
            return

        if topic.kind == wire.MSG and topic.device != transport.device:
            self._send_empty(404)
            return

        length_header = self.headers.get("Content-Length")
        if length_header is None:
            self._send_empty(400, close=True)
            return
        try:
            content_length = int(length_header)
        except ValueError:
            self._send_empty(400, close=True)
            return
        if content_length < 0:
            self._send_empty(400, close=True)
            return

        cap = _CAPS_BY_KIND[topic.kind]
        if content_length > cap:
            self._send_empty(413, close=True)
            return

        try:
            raw = self.rfile.read(content_length)
        except OSError:
            self.close_connection = True
            return
        if len(raw) != content_length:
            self._send_empty(400, close=True)
            return

        if topic.kind == wire.MSG:
            self._handle_msg(transport, topic, raw)
        else:
            self._handle_state(transport, topic, raw)

    def _handle_state(self, transport: "HttpTransport", topic: wire.Topic, raw: bytes) -> None:
        try:
            payload = wire.decode_payload(raw)
            _validate_state_payload(topic, payload)
        except wire.WireError:
            self._send_empty(400)
            return
        transport.reset_peer_backoff(topic.device)
        transport.post_event(HttpStateReceived(topic, payload))
        self._send_empty(204)

    def _handle_msg(self, transport: "HttpTransport", topic: wire.Topic, raw: bytes) -> None:
        try:
            message = wire.validate_message(wire.decode_payload(raw), topic.device, topic.agent)
        except wire.WireError:
            self._send_empty(400)
            return
        sender_device, _ = wire.parse_address(message["from"])
        transport.reset_peer_backoff(sender_device)

        future: concurrent.futures.Future = concurrent.futures.Future()
        transport.post_event(HttpMessageReceived(topic, raw, future))
        try:
            answer = future.result(timeout=MSG_HANDLER_WAIT_S)
        except Exception:
            self._send_empty(503, close=True)
            return

        if answer is None:
            self._send_empty(204)
        else:
            self._send_json(200, wire.encode_payload(answer))


class _PeerWorker:
    """One coalescing state-push worker thread per peer with HTTP/1.1 keep-alive and backoff."""

    def __init__(
        self,
        peer: Peer,
        sink: Callable[[object], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.peer = peer
        self._sink = sink
        self._clock = clock
        self._cond = threading.Condition()
        self._pending_hello: Optional[tuple[str, bytes]] = None
        self._pending_beat: Optional[tuple[str, bytes]] = None
        self._pending_events: list[tuple[str, bytes]] = []
        self._pending_leave: Optional[tuple[str, bytes, Callable[[], None]]] = None
        self._backoff_index = 0
        self._backoff_until = 0.0
        self._stopped = False
        self._conn: Optional[http.client.HTTPConnection] = None
        self._thread = threading.Thread(
            target=self._run, name=f"agent-mesh-peer-{peer.device}", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
        self._close_conn()

    def reset_backoff(self) -> None:
        with self._cond:
            if self._backoff_index != 0 or self._backoff_until != 0.0:
                self._backoff_index = 0
                self._backoff_until = 0.0
                self._cond.notify_all()

    def enqueue_hello(self, path: str, payload: bytes) -> None:
        with self._cond:
            if self._pending_leave is not None:
                return
            self._pending_hello = (path, payload)
            self._cond.notify_all()

    def enqueue_beat(self, path: str, payload: bytes) -> None:
        with self._cond:
            if self._pending_leave is not None:
                return
            self._pending_beat = (path, payload)
            # A newer beat carries the full live agent list and supersedes queued events.
            self._pending_events.clear()
            self._cond.notify_all()

    def enqueue_event(self, path: str, payload: bytes) -> None:
        with self._cond:
            if self._pending_leave is not None:
                return
            self._pending_events.append((path, payload))
            self._cond.notify_all()

    def enqueue_leave(self, path: str, payload: bytes, on_done: Callable[[], None]) -> None:
        with self._cond:
            self._pending_hello = None
            self._pending_beat = None
            self._pending_events.clear()
            self._pending_leave = (path, payload, on_done)
            self._backoff_until = 0.0
            self._cond.notify_all()

    def _has_work(self) -> bool:
        return (
            self._pending_leave is not None
            or self._pending_hello is not None
            or self._pending_beat is not None
            or bool(self._pending_events)
        )

    def _pop_work(self) -> Optional[tuple[str, bytes, Optional[Callable[[], None]]]]:
        if self._pending_leave is not None:
            path, payload, on_done = self._pending_leave
            self._pending_leave = None
            return path, payload, on_done
        if self._pending_hello is not None:
            path, payload = self._pending_hello
            self._pending_hello = None
            return path, payload, None
        if self._pending_beat is not None:
            path, payload = self._pending_beat
            self._pending_beat = None
            return path, payload, None
        if self._pending_events:
            path, payload = self._pending_events.pop(0)
            return path, payload, None
        return None

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._stopped:
                    if self._pending_leave is not None:
                        break
                    if not self._has_work():
                        self._cond.wait()
                        continue
                    wait_s = self._backoff_until - self._clock()
                    if wait_s > 0:
                        self._cond.wait(timeout=wait_s)
                        continue
                    break
                if self._stopped and self._pending_leave is None:
                    break
                item = self._pop_work()
            if item is None:
                continue
            path, payload, on_done = item
            try:
                self._send(path, payload)
            finally:
                if on_done is not None:
                    on_done()
        self._close_conn()

    def _close_conn(self) -> None:
        conn = self._conn
        self._conn = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _post_once(self, path: str, payload: bytes) -> int:
        if self._conn is None:
            self._conn = http.client.HTTPConnection(
                self.peer.host, self.peer.port, timeout=CONNECT_TIMEOUT_S
            )
        headers = {
            "Content-Type": "application/json",
            "Content-Length": str(len(payload)),
            "Connection": "keep-alive",
        }
        self._conn.request("POST", path, body=payload, headers=headers)
        resp = self._conn.getresponse()
        resp.read()
        return resp.status

    def _send(self, path: str, payload: bytes) -> None:
        reused = self._conn is not None
        try:
            status = self._post_once(path, payload)
        except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError):
            self._close_conn()
            if not reused:
                self._record_failure(refused=False)
                return
            # Retry once on a fresh connection when a stale keep-alive socket closed.
            try:
                status = self._post_once(path, payload)
            except ConnectionRefusedError:
                self._close_conn()
                self._record_failure(refused=True)
                return
            except (OSError, http.client.HTTPException):
                self._close_conn()
                self._record_failure(refused=False)
                return
        except ConnectionRefusedError:
            self._close_conn()
            self._record_failure(refused=True)
            return
        except (OSError, http.client.HTTPException):
            self._close_conn()
            self._record_failure(refused=False)
            return

        if 200 <= status < 300:
            with self._cond:
                self._backoff_index = 0
                self._backoff_until = 0.0
        else:
            self._close_conn()
            self._record_failure(refused=False)

    def _record_failure(self, refused: bool) -> None:
        if refused:
            self._sink(PeerRefused(self.peer.device))
        with self._cond:
            delay = PEER_BACKOFF_S[min(self._backoff_index, len(PEER_BACKOFF_S) - 1)]
            self._backoff_index += 1
            self._backoff_until = self._clock() + delay


class HttpTransport:
    """P2P HTTP/1.1 transport: inbound server + per-peer state workers + message pool."""

    def __init__(
        self,
        config: Config,
        sink: Callable[[object], None],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self.device = config.device
        self._sink = sink
        self._clock = clock
        self._peers: dict[str, Peer] = {peer.device: peer for peer in config.peers}
        self._workers: dict[str, _PeerWorker] = {
            peer.device: _PeerWorker(peer, sink, clock) for peer in config.peers
        }
        self._server: Optional[_MeshHTTPServer] = None
        self._server_thread: Optional[threading.Thread] = None
        self._msg_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._closed = False

    @property
    def port(self) -> int:
        if self._server is not None:
            return self._server.server_port
        return self._config.port

    def post_event(self, event: object) -> None:
        self._sink(event)

    def reset_peer_backoff(self, device: str) -> None:
        worker = self._workers.get(device)
        if worker is not None:
            worker.reset_backoff()

    def start(self) -> None:
        self._server = _MeshHTTPServer(
            (self._config.bind, self._config.port), _MeshRequestHandler, self
        )
        self._server_thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="agent-mesh-http-server",
            daemon=True,
        )
        self._server_thread.start()
        self._msg_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=MSG_POOL_WORKERS, thread_name_prefix="agent-mesh-msg"
        )
        for worker in self._workers.values():
            worker.start()

    def _target_workers(self, peers: Optional[Iterable[str]]) -> list[_PeerWorker]:
        if peers is None:
            return list(self._workers.values())
        return [self._workers[name] for name in peers if name in self._workers]

    def push_hello(self, path: str, payload: bytes, peers: Optional[Iterable[str]] = None) -> None:
        for worker in self._target_workers(peers):
            worker.enqueue_hello(path, payload)

    def push_beat(self, path: str, payload: bytes, peers: Optional[Iterable[str]] = None) -> None:
        for worker in self._target_workers(peers):
            worker.enqueue_beat(path, payload)

    def push_event(self, path: str, payload: bytes) -> None:
        for worker in self._workers.values():
            worker.enqueue_event(path, payload)

    def push_leave(self, path: str, payload: bytes, peers: Iterable[str]) -> None:
        targets = self._target_workers(peers)
        if not targets:
            self._sink(LeaveDone())
            return
        remaining = len(targets)
        lock = threading.Lock()

        def on_one_done() -> None:
            nonlocal remaining
            with lock:
                remaining -= 1
                done = remaining == 0
            if done:
                self._sink(LeaveDone())

        for worker in targets:
            worker.enqueue_leave(path, payload, on_one_done)

    def send_message(
        self, device: str, path: str, payload: bytes, message_id: Optional[str] = None
    ) -> None:
        peer = self._peers.get(device)
        if peer is None:
            if message_id is not None:
                self._sink(HttpMsgFailure(message_id, FAIL_CONNECT, detail="unknown peer"))
            return
        if self._msg_pool is None or self._closed:
            if message_id is not None:
                self._sink(HttpMsgFailure(message_id, FAIL_CONNECT, detail="transport closed"))
            return
        self._msg_pool.submit(self._send_message_task, peer, path, payload, message_id)

    def _send_message_task(
        self, peer: Peer, path: str, payload: bytes, message_id: Optional[str]
    ) -> None:
        conn = http.client.HTTPConnection(peer.host, peer.port, timeout=MSG_CONNECT_TIMEOUT_S)
        try:
            conn.connect()
        except ConnectionRefusedError as err:
            conn.close()
            self._sink(PeerRefused(peer.device))
            if message_id is not None:
                self._sink(HttpMsgFailure(message_id, FAIL_CONNECT, detail=str(err)))
            return
        except OSError as err:
            conn.close()
            if message_id is not None:
                self._sink(HttpMsgFailure(message_id, FAIL_CONNECT, detail=str(err)))
            return

        try:
            if conn.sock is not None:
                conn.sock.settimeout(MSG_READ_TIMEOUT_S)
            headers = {
                "Content-Type": "application/json",
                "Content-Length": str(len(payload)),
                "Connection": "close",
            }
            try:
                conn.request("POST", path, body=payload, headers=headers)
            except (BrokenPipeError, ConnectionResetError):
                # The server may have sent an early error (e.g. 413) and closed before reading the body.
                pass
            resp = conn.getresponse()
            body = resp.read()
            status = resp.status
        except (OSError, http.client.HTTPException) as err:
            if message_id is not None:
                self._sink(HttpMsgFailure(message_id, FAIL_AFTER_SEND, detail=str(err)))
            return
        finally:
            conn.close()

        if message_id is None:
            return
        if status == 200:
            self._sink(HttpMsgAnswer(message_id, body))
        else:
            self._sink(HttpMsgFailure(message_id, FAIL_HTTP_STATUS, status=status))

    def close(self) -> None:
        self._closed = True
        for worker in self._workers.values():
            worker.stop()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._msg_pool is not None:
            self._msg_pool.shutdown(wait=False, cancel_futures=True)
            self._msg_pool = None
