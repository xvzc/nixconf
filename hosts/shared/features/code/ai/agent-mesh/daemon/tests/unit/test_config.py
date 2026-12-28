import json
from pathlib import Path

import pytest

from agent_mesh import config
from agent_mesh.config import (
    ConfigError,
    Peer,
    is_device_name,
    is_ulid,
    load_config,
    load_config_dict,
    resolve_config_path,
)

BASE = {"device": "nixos-desktop-01"}


def test_defaults():
    cfg = load_config_dict(BASE)
    assert cfg.device == "nixos-desktop-01"
    assert cfg.bind == "0.0.0.0"
    assert cfg.port == 7788
    assert cfg.peers == ()
    assert cfg.directory == Path("~/.cache/agent-mesh").expanduser()
    assert cfg.log_level == "INFO"


def test_overrides():
    cfg = load_config_dict(
        {
            **BASE,
            "bind": "127.0.0.1",
            "port": 8899,
            "peers": [
                {"device": "macbook", "url": "http://macbook.ts.net"},
                {"device": "other", "url": "http://100.64.0.2:7790"},
            ],
            "dir": "/tmp/mesh",
            "log_level": "debug",
        }
    )
    assert cfg.bind == "127.0.0.1"
    assert cfg.port == 8899
    assert cfg.peers == (
        Peer("macbook", "macbook.ts.net", 8899),
        Peer("other", "100.64.0.2", 7790),
    )
    assert cfg.directory == Path("/tmp/mesh")
    assert cfg.log_level == "DEBUG"


def test_load_config_from_file_and_path_resolution(tmp_path):
    cfg_file = tmp_path / "agent-mesh" / "config.json"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text(json.dumps({"device": "macbook-air-m2", "port": 7799}), encoding="utf-8")

    assert resolve_config_path({"AGENT_MESH_CONFIG": str(cfg_file)}) == cfg_file
    assert resolve_config_path({"XDG_CONFIG_HOME": str(tmp_path)}) == cfg_file
    assert resolve_config_path({}) == Path("~/.config/agent-mesh/config.json").expanduser()

    cfg = load_config({"AGENT_MESH_CONFIG": str(cfg_file)})
    assert cfg.device == "macbook-air-m2"
    assert cfg.port == 7799

    cfg2 = load_config(cfg_file)
    assert cfg2 == cfg


def test_missing_or_invalid_json_file(tmp_path):
    with pytest.raises(ConfigError, match="could not read"):
        load_config(tmp_path / "missing.json")

    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid JSON"):
        load_config(bad)


def test_peers_parsing_and_self_filtering():
    cfg = load_config_dict(
        {
            **BASE,
            "peers": [
                {"device": "nixos-desktop-01", "url": "http://127.0.0.1:7788"},
                "nixos-desktop-01.ts.net",
                {"device": "macbook-air-m2", "url": "http://macbook-air-m2.tail123.ts.net:7789"},
                {"device": "linux-box", "url": "http://100.64.0.5:7788"},
                {"device": "ipv6-box", "url": "http://[fd7a:115c:a1e0::1]:7791"},
            ],
        }
    )
    assert cfg.peers == (
        Peer("macbook-air-m2", "macbook-air-m2.tail123.ts.net", 7789),
        Peer("linux-box", "100.64.0.5", 7788),
        Peer("ipv6-box", "fd7a:115c:a1e0::1", 7791),
    )


def test_peers_rejects_duplicates():
    with pytest.raises(ConfigError, match="duplicate"):
        load_config_dict(
            {
                **BASE,
                "peers": [
                    {"device": "macbook", "url": "http://macbook.ts.net:7788"},
                    {"device": "macbook", "url": "http://100.64.0.2:7788"},
                ],
            }
        )


@pytest.mark.parametrize(
    "peers",
    [
        [{"device": "macbook", "url": "https://macbook.ts.net:7788"}],
        [{"device": "macbook", "url": "mqtt://macbook.ts.net:1883"}],
        [{"device": "macbook", "url": "macbook.ts.net:7788"}],
        [{"device": "UPPER", "url": "http://100.64.0.1:7788"}],
        [{"device": "macbook", "url": "http://100.64.0.1:0"}],
        [{"device": "macbook", "url": "http://100.64.0.1:70000"}],
        [{"device": "macbook", "url": "http://100.64.0.1:abc"}],
        [{"device": "macbook", "url": "http://100.64.0.1:7788/extra"}],
        [{"device": "macbook", "url": "http://"}],
        ["MacBook.ts.net"],
        ["[::1]:7788"],
        "not-a-list",
    ],
)
def test_peers_rejects_invalid_entries(peers):
    with pytest.raises(ConfigError):
        load_config_dict({**BASE, "peers": peers})


def test_required_device():
    with pytest.raises(ConfigError, match="device"):
        load_config_dict({})


@pytest.mark.parametrize("device", ["MacBook", "a_b", "a/b", "../x", "a b", "a\n", "é"])
def test_invalid_device_names(device):
    with pytest.raises(ConfigError):
        load_config_dict({**BASE, "device": device})


@pytest.mark.parametrize("port", ["abc", 0, 70000, -1, True])
def test_invalid_port(port):
    with pytest.raises(ConfigError, match="port"):
        load_config_dict({**BASE, "port": port})


def test_invalid_log_level():
    with pytest.raises(ConfigError, match="log_level"):
        load_config_dict({**BASE, "log_level": "loud"})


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
    assert config.DEFAULT_PORT == 7788
    assert config.DEFAULT_BIND == "0.0.0.0"
    assert config.CONNECT_TIMEOUT_S == 2.0
    assert config.MSG_CONNECT_TIMEOUT_S == 5.0
    assert config.MSG_READ_TIMEOUT_S == 10.0
    assert config.PEER_BACKOFF_S == (1.0, 2.0, 4.0, 5.0)
    assert config.STOP_WAIT_S == 2.0
