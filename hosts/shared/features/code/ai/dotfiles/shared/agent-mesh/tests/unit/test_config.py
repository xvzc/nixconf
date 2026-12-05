from pathlib import Path

import pytest

from agent_mesh import config
from agent_mesh.config import ConfigError, is_device_name, is_ulid, load_config

BASE = {"AGENT_MESH_DEVICE": "nixos-desktop-01", "AGENT_MESH_BROKER": "broker.example"}


def test_defaults():
    cfg = load_config(BASE)
    assert cfg.device == "nixos-desktop-01"
    assert cfg.broker == "broker.example"
    assert cfg.port == 1883
    assert cfg.directory == Path("~/.cache/agent-mesh").expanduser()
    assert cfg.log_level == "INFO"


def test_overrides():
    cfg = load_config(
        {**BASE, "AGENT_MESH_PORT": "1884", "AGENT_MESH_DIR": "/tmp/mesh", "AGENT_MESH_LOG_LEVEL": "debug"}
    )
    assert (cfg.port, cfg.directory, cfg.log_level) == (1884, Path("/tmp/mesh"), "DEBUG")


@pytest.mark.parametrize("missing", ["AGENT_MESH_DEVICE", "AGENT_MESH_BROKER"])
def test_required_variables(missing):
    env = {k: v for k, v in BASE.items() if k != missing}
    with pytest.raises(ConfigError, match=missing):
        load_config(env)


@pytest.mark.parametrize("device", ["MacBook", "a_b", "a/b", "../x", "a b", "a\n", "é"])
def test_invalid_device_names(device):
    with pytest.raises(ConfigError):
        load_config({**BASE, "AGENT_MESH_DEVICE": device})


@pytest.mark.parametrize("port", ["abc", "0", "70000", "-1"])
def test_invalid_port(port):
    with pytest.raises(ConfigError, match="PORT"):
        load_config({**BASE, "AGENT_MESH_PORT": port})


def test_invalid_log_level():
    with pytest.raises(ConfigError, match="LOG_LEVEL"):
        load_config({**BASE, "AGENT_MESH_LOG_LEVEL": "loud"})


def test_name_predicates():
    assert is_device_name("macbook-air-m2")
    assert not is_device_name("Mac")
    assert not is_device_name("")
    assert not is_device_name(None)
    assert is_ulid("01JDV1Z4R8C2B7K9M3N5P7Q1S3")
    assert not is_ulid("01JDV1Z4R8C2B7K9M3N5P7Q1S")
    assert not is_ulid("01JDV1Z4R8C2B7K9M3N5P7Q1SI")  # I is not Crockford
    assert not is_ulid("../x")


def test_constants_match_protocol():
    assert config.ROOT == "agent-mesh/v1"
    assert (config.BEAT_S, config.DEVICE_TIMEOUT_S, config.AGENT_HANG_S) == (2, 7, 15)
    assert config.MAX_MSG_BYTES == 64 * 1024
    assert (config.RATE_MAX, config.RATE_WINDOW_S) == (10, 60)
