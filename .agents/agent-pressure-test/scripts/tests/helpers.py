import json
import pathlib
import sys

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
APT_DIR = SCRIPTS.parent
TESTDATA = pathlib.Path(__file__).resolve().parent / "testdata"
sys.path.insert(0, str(SCRIPTS))


def make_bundle(directory):
    """A fake agents bundle with the same file layout as `make agents` output."""
    directory = pathlib.Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    names = ["architect", "developer", "documenter", "lead", "reviewer", "scout"]
    (directory / "system.md").write_text("global instructions\n")
    (directory / "claude_agents.json").write_text(
        json.dumps({n: {"description": n, "prompt": n, "tools": []} for n in names}))
    return directory


def make_pi_bundle(directory):
    """A fake pi bundle with the same file layout as `make agents CLIENT=pi` output."""
    directory = pathlib.Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("architect", "developer", "documenter", "reviewer", "scout"):
        tools = "tools:\n  - read\n  - bash\n" if name == "reviewer" else ""
        (directory / f"{name}.md").write_text(f"---\nname: {name}\n{tools}---\n\n{name} prompt\n")
    (directory / "lead.md").write_text("lead prompt\n")
    (directory / "system.md").write_text("global instructions\n")
    return directory


def read_text(path):
    with open(path) as f:
        return f.read()
