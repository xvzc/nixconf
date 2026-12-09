"""Local file helpers: whole-file writes and tolerant reads."""

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Union

TMP_PREFIX = ".tmp-"


def atomic_write(path: Path, data: Union[str, bytes]) -> None:
    """Write `data` so no reader sees half a file: a `.tmp-*` file next to it, then a rename."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=TMP_PREFIX)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def read_json(path: Path) -> Any:
    """The parsed JSON file, or None if it is missing or does not parse (yet)."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def list_json(directory: Path) -> list[Path]:
    """The `*.json` files of a directory in name order, without `.tmp-*`; empty if it is missing."""
    try:
        entries = sorted(Path(directory).iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [
        entry
        for entry in entries
        if entry.suffix == ".json" and not entry.name.startswith(TMP_PREFIX) and entry.is_file()
    ]
