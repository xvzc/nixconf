"""Fixtures for the integration tests: a local mosquitto, daemons run from source, and fake agents.

Everything talks to 127.0.0.1 only. The tests need `mosquitto` on PATH and are skipped without it.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

import paho.mqtt.client as paho
import pytest
from paho.mqtt.enums import CallbackAPIVersion

from agent_mesh.ulid import MonotonicUlid

SOURCE_DIR = Path(__file__).resolve().parents[2] / "src"
ROOT = "agent-mesh/v1"
REFRESH_S = 3

_ids = MonotonicUlid()
_timings: list[tuple[str, float]] = []


def new_ulid() -> str:
    return _ids.next()


def wait_for(condition: Callable[[], object], timeout: float, what: str, interval: float = 0.05) -> float:
    """Poll until `condition()` is truthy; return the seconds it took, or fail after `timeout`."""
    started = time.monotonic()
    while True:
        if condition():
            return time.monotonic() - started
        if time.monotonic() - started > timeout:
            raise AssertionError(f"timed out after {timeout} s waiting for {what}")
        time.sleep(interval)


def write_json_atomic(path: Path, content: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp-{uuid.uuid4().hex}"
    tmp.write_text(json.dumps(content))
    os.replace(tmp, path)


def read_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def timing():
    """`timing(name, seconds)` records an observed duration for the end-of-run summary."""
    return lambda name, seconds: _timings.append((name, seconds))


def pytest_terminal_summary(terminalreporter):
    if _timings:
        terminalreporter.section("observed timings")
        for name, seconds in _timings:
            terminalreporter.write_line(f"{name}: {seconds:.2f} s")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call" and report.failed:
        for name, path in getattr(item, "mesh_logs", []):
            text = path.read_text(errors="replace") if path.exists() else ""
            report.sections.append((f"daemon log {name}", text))


class Broker:
    """A mosquitto on a free port that can be stopped and started again on the same port."""

    def __init__(self, directory: Path) -> None:
        self.port = free_port()
        self._config = directory / "mosquitto.conf"
        self._config.write_text(
            f"listener {self.port} 127.0.0.1\nallow_anonymous true\npersistence false\n"
        )
        self._proc: Optional[subprocess.Popen] = None

    def start(self) -> None:
        self._proc = subprocess.Popen(
            ["mosquitto", "-c", str(self._config)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        def accepts() -> bool:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    return True
            except OSError:
                return False

        wait_for(accepts, 10, "mosquitto to listen")

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.kill()
            self._proc.wait()
        self._proc = None


class Daemon:
    """`python -m agent_mesh` from source for one device, with its log in a file."""

    def __init__(self, device: str, directory: Path, port: int, log_path: Path) -> None:
        self.device = device
        self.directory = directory
        self.log_path = log_path
        self._env = {
            **os.environ,
            # The inherited path carries the dependencies when they are not installed.
            "PYTHONPATH": os.pathsep.join(filter(None, [str(SOURCE_DIR), os.environ.get("PYTHONPATH")])),
            "PYTHONDONTWRITEBYTECODE": "1",
            "AGENT_MESH_DEVICE": device,
            "AGENT_MESH_BROKER": "127.0.0.1",
            "AGENT_MESH_PORT": str(port),
            "AGENT_MESH_DIR": str(directory),
            "AGENT_MESH_LOG_LEVEL": "DEBUG",
        }
        self.proc: Optional[subprocess.Popen] = None

    def start(self) -> "Daemon":
        with self.log_path.open("ab") as log:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "agent_mesh"], env=self._env, stdout=log, stderr=log
            )
        return self

    def daemon_json(self) -> Optional[dict]:
        return read_json(self.directory / "daemon.json")

    def wait_connected(self, timeout: float = 10) -> None:
        wait_for(lambda: (self.daemon_json() or {}).get("connected") is True, timeout, f"{self.device} to connect")

    def wait_exit(self, timeout: float) -> int:
        return self.proc.wait(timeout=timeout)

    def terminate(self) -> None:
        self.proc.terminate()

    def kill(self) -> None:
        self.proc.kill()
        self.proc.wait()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop_quietly(self) -> None:
        if self.running():
            self.proc.kill()
            self.proc.wait()

    # What the daemon wrote for its agents.

    def mirrored(self, device: str, agent_id: str) -> Optional[dict]:
        return read_json(self.directory / "agents" / device / f"{agent_id}.json")

    def device_alive(self, device: str) -> Optional[bool]:
        content = read_json(self.directory / "devices" / f"{device}.json")
        return None if content is None else content["alive"]

    def inbox(self, agent_id: str) -> list[dict]:
        directory = self.directory / "inbox" / agent_id
        if not directory.is_dir():
            return []
        files = sorted(p for p in directory.glob("*.json") if not p.name.startswith(".tmp-"))
        return [m for m in (read_json(p) for p in files) if m is not None]

    def answer_to(self, agent_id: str, message_id: str) -> Optional[dict]:
        return next((m for m in self.inbox(agent_id) if m.get("reply_to") == message_id), None)

    def send_text(self, agent_id: str, target: str, body: str = "hello", message_id: Optional[str] = None) -> str:
        message_id = message_id or new_ulid()
        write_json_atomic(
            self.directory / "outbox" / agent_id / f"{message_id}.json",
            text_message(message_id, f"{self.device}/{agent_id}", target, body),
        )
        return message_id


def text_message(message_id: str, sender: str, target: str, body: str = "hello") -> dict:
    return {
        "v": 1,
        "id": message_id,
        "from": sender,
        "to": target,
        "ts": int(time.time() * 1000),
        "kind": "text",
        "body": body,
        "reply_to": None,
    }


class FakeAgent:
    """A `sleep` process with an agent record that a thread rewrites every few seconds."""

    def __init__(self, daemon: Daemon) -> None:
        self.daemon = daemon
        self.agent_id = new_ulid()
        self.address = f"{daemon.device}/{self.agent_id}"
        self.path = daemon.directory / "agents" / daemon.device / f"{self.agent_id}.json"
        self.process = subprocess.Popen(["sleep", "600"])
        self.record = {
            "v": 1,
            "client_type": "claude-code",
            "device": daemon.device,
            "agent_id": self.agent_id,
            "session_id": str(uuid.uuid4()),
            "started_at": int(time.time() * 1000),
            "name": f"fake-{daemon.device}",
            "state": "idle",
            "cwd": "/tmp",
            "pid": self.process.pid,
            "updated_at": int(time.time() * 1000),
        }
        self.last_refresh_at = time.monotonic()
        self._refreshing = threading.Event()
        self._refreshing.set()
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._write()
        self._thread = threading.Thread(target=self._refresh_loop, daemon=True)
        self._thread.start()

    def _write(self) -> None:
        with self._lock:
            write_json_atomic(self.path, self.record)
            self.last_refresh_at = time.monotonic()

    def _refresh_loop(self) -> None:
        while not self._closed.wait(REFRESH_S):
            if self._refreshing.is_set():
                self._write()

    def set_state(self, state: str) -> None:
        self.record = {**self.record, "state": state, "updated_at": int(time.time() * 1000)}
        self._write()

    def pause_refresh(self) -> None:
        self._refreshing.clear()

    def resume_refresh(self) -> None:
        self._refreshing.set()
        self._write()

    def crash(self) -> None:
        self.process.kill()
        self.process.wait()

    def close(self) -> None:
        self._closed.set()
        self._thread.join(timeout=REFRESH_S + 1)
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()


class RawClient:
    """A bare paho MQTT 5 client that records what it receives."""

    def __init__(self, port: int) -> None:
        self.messages: list[tuple[str, bytes]] = []
        self._lock = threading.Lock()
        self._subscribed = threading.Event()
        self._client = paho.Client(
            CallbackAPIVersion.VERSION2, client_id=f"raw-{uuid.uuid4().hex[:8]}", protocol=paho.MQTTv5
        )
        self._client.on_message = self._on_message
        self._client.on_subscribe = lambda *args: self._subscribed.set()
        self._client.connect("127.0.0.1", port)
        self._client.loop_start()

    def _on_message(self, client, userdata, message) -> None:
        with self._lock:
            self.messages.append((message.topic, message.payload))

    def subscribe(self, topic_filter: str) -> None:
        self._subscribed.clear()
        self._client.subscribe(f"{ROOT}/{topic_filter}", qos=1)
        assert self._subscribed.wait(10), "no SUBACK"

    def publish(self, topic: str, payload: dict, qos: int = 1) -> None:
        info = self._client.publish(f"{ROOT}/{topic}", json.dumps(payload), qos=qos)
        info.wait_for_publish(10)

    def received(self, topic_prefix: str = "") -> list[dict]:
        with self._lock:
            return [
                json.loads(payload)
                for topic, payload in self.messages
                if topic.startswith(f"{ROOT}/{topic_prefix}")
            ]

    def close(self) -> None:
        self._client.disconnect()
        self._client.loop_stop()


class Mesh:
    """A broker plus factories for daemons, fake agents and raw clients; `close()` kills them all."""

    def __init__(self, directory: Path, item) -> None:
        self.directory = directory
        self._item = item
        self.broker = Broker(directory)
        self._daemons: list[Daemon] = []
        self._agents: list[FakeAgent] = []
        self._clients: list[RawClient] = []

    def daemon(self, device: str, name: Optional[str] = None) -> Daemon:
        name = name or device
        daemon = Daemon(device, self.directory / name, self.broker.port, self.directory / f"{name}.log")
        self._daemons.append(daemon)
        self._item.mesh_logs.append((name, daemon.log_path))
        return daemon.start()

    def agent(self, daemon: Daemon) -> FakeAgent:
        agent = FakeAgent(daemon)
        self._agents.append(agent)
        return agent

    def client(self) -> RawClient:
        client = RawClient(self.broker.port)
        self._clients.append(client)
        return client

    def pair(self) -> tuple[Daemon, Daemon]:
        """Daemons `test-a` and `test-b`, each seeing the other as alive."""
        a, b = self.daemon("test-a"), self.daemon("test-b")
        wait_for(lambda: a.device_alive("test-b") and b.device_alive("test-a"), 15, "both devices to see each other")
        return a, b

    def close(self) -> None:
        for client in self._clients:
            try:
                client.close()
            except Exception:
                pass
        for agent in self._agents:
            agent.close()
        for daemon in self._daemons:
            daemon.stop_quietly()
        self.broker.stop()


@pytest.fixture
def mesh(request):
    if shutil.which("mosquitto") is None:
        pytest.skip("mosquitto is not on PATH")
    request.node.mesh_logs = []
    directory = Path(tempfile.mkdtemp(prefix="agent-mesh-it-"))
    mesh = Mesh(directory, request.node)
    try:
        mesh.broker.start()
        yield mesh
    finally:
        mesh.close()
        shutil.rmtree(directory, ignore_errors=True)
