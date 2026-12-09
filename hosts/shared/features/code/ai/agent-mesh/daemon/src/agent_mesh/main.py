"""Daemon entry point.

Exit codes: 0 on a clean stop, when another daemon holds the lock, or when another daemon
of this device takes the MQTT session over; 2 on a configuration error; anything else is a crash.
"""

import fcntl
import functools
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Optional

from agent_mesh.config import ConfigError, load_config
from agent_mesh.engine import Engine
from agent_mesh.mqtt import MqttConnection

log = logging.getLogger("agent_mesh")

LOCK_NAME = "daemon.lock"


def acquire_lock(path: Path) -> Optional[int]:
    """Lock `path` until the process ends and return the open descriptor; None if another process holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def main() -> int:
    logging.basicConfig(
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        log.error("configuration error: %s", error)
        return 2
    log.setLevel(config.log_level)
    log.info("configuration: %s", config)

    lock_path = config.directory / LOCK_NAME
    lock_fd = acquire_lock(lock_path)
    if lock_fd is None:
        log.info("another daemon holds %s; exiting", lock_path)
        return 0

    connect = functools.partial(
        MqttConnection,
        client_id=f"agent-mesh-{config.device}",
        host=config.broker,
        port=config.port,
    )
    engine = Engine(config.device, config.directory, connect)
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: engine.request_stop())
    log.info("starting: run %s", engine.run_id)
    try:
        exit_code = engine.run()
    finally:
        os.close(lock_fd)
    log.info("stopped")
    return exit_code
