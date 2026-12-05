import json

import pytest

from agent_mesh import files


def test_atomic_write_creates_file_and_parents(tmp_path):
    target = tmp_path / "a" / "b" / "x.json"
    files.atomic_write(target, '{"k": 1}')
    assert json.loads(target.read_text()) == {"k": 1}
    assert [p.name for p in target.parent.iterdir()] == ["x.json"]


def test_atomic_write_accepts_bytes_and_replaces(tmp_path):
    target = tmp_path / "x.json"
    files.atomic_write(target, b"1")
    files.atomic_write(target, b"2")
    assert target.read_bytes() == b"2"


def test_atomic_write_uses_tmp_file_in_same_directory(tmp_path, monkeypatch):
    seen = []
    real_replace = files.os.replace

    def spy(src, dst):
        seen.append((src, dst))
        return real_replace(src, dst)

    monkeypatch.setattr(files.os, "replace", spy)
    target = tmp_path / "x.json"
    files.atomic_write(target, "{}")
    (src, dst), = seen
    assert src.startswith(str(tmp_path) + "/.tmp-")
    assert dst == target


def test_atomic_write_failure_leaves_no_temp_file(tmp_path, monkeypatch):
    def boom(src, dst):
        raise OSError("nope")

    monkeypatch.setattr(files.os, "replace", boom)
    with pytest.raises(OSError):
        files.atomic_write(tmp_path / "x.json", "{}")
    assert list(tmp_path.iterdir()) == []


def test_read_json(tmp_path):
    good = tmp_path / "good.json"
    good.write_text('{"a": [1, 2]}')
    assert files.read_json(good) == {"a": [1, 2]}


def test_read_json_returns_none_when_missing_or_unparseable(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"a": ')
    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe\x00")
    assert files.read_json(tmp_path / "missing.json") is None
    assert files.read_json(bad) is None
    assert files.read_json(binary) is None
    assert files.read_json(tmp_path) is None  # a directory


def test_list_json_ignores_tmp_and_other_files(tmp_path):
    for name in ("b.json", "a.json", ".tmp-xyz.json", ".tmp-abc", ".cursor", "c.txt"):
        (tmp_path / name).write_text("{}")
    (tmp_path / "dir.json").mkdir()
    assert [p.name for p in files.list_json(tmp_path)] == ["a.json", "b.json"]


def test_list_json_missing_directory(tmp_path):
    assert files.list_json(tmp_path / "nope") == []


def test_list_json_never_returns_atomic_write_temp(tmp_path):
    files.atomic_write(tmp_path / "x.json", "{}")
    assert [p.name for p in files.list_json(tmp_path)] == ["x.json"]


def test_read_json_of_deeply_nested_content_is_none(tmp_path):
    path = tmp_path / "x.json"
    # Deep enough to exceed the recursion limit of the json module on every Python version.
    path.write_text("[" * 1_000_000 + "]" * 1_000_000)
    assert files.read_json(path) is None
