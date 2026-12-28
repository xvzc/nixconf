"""Adapters turn a prepared run into a queue job and a log into normalized parts."""

import dataclasses
import os
import re
import shutil

from .. import AptError

TOOL_KINDS = {
    "bash": "shell",
    "read": "read",
    "edit": "edit",
    "multiedit": "edit",
    "notebookedit": "edit",
    "write": "write",
    "glob": "glob",
    "find": "glob",
    "ls": "glob",
    "grep": "grep",
    "webfetch": "webfetch",
    "websearch": "websearch",
    "task": "subagent",
    "agent": "subagent",
    # Antigravity CLI
    "run_command": "shell",
    "view_file": "read",
    "read_file": "read",
    "replace_file_content": "edit",
    "multi_replace_file_content": "edit",
    "edit_file": "edit",
    "write_to_file": "write",
    "write_file": "write",
    "list_dir": "glob",
    "find_by_name": "glob",
    "grep_search": "grep",
    "read_url_content": "webfetch",
    "search_web": "websearch",
    "invoke_subagent": "subagent",
}

# A tool refused by a permission rule or an approval prompt nobody can answer, as
# opposed to a tool that ran and failed.
DENIED = re.compile(
    r"cannot ask the user for permission|prevents you from using this|has been denied"
    r"|was denied|denied by (?:the )?(?:user|permission|rule|policy|pre-tool hook)|denied permission"
    r"|requires? (?:user )?approval",
    re.I,
)


# Run Options tokens every adapter applies the same way, through the job's environment.
# no-go: PATH without the directories that hold `go`; these tools must stay reachable.
COMMON_TOKENS = frozenset({"no-go"})
NO_GO_KEEPS = ("git", "make", "devenv")


def path_without_go(path):
    """Returns `path` without the directories that hold an executable `go`."""
    kept = [d for d in path.split(os.pathsep)
            if d and not shutil.which("go", path=d)]
    stripped = os.pathsep.join(kept)
    lost = [t for t in NO_GO_KEEPS if not shutil.which(t, path=stripped)]
    if lost:
        raise AptError(f"no-go: removing go from PATH also removes {', '.join(lost)}")
    return stripped


def tool_kind(native_name):
    return TOOL_KINDS.get(native_name.lower(), "other")


def tool_call(native_name, tool_input, status="ok", error=None):
    kind = tool_kind(native_name)
    command = None
    if kind == "shell" and isinstance(tool_input, dict):
        command = tool_input.get("command", tool_input.get("CommandLine"))
    return {
        "name": kind,
        "native_name": native_name,
        "input": tool_input,
        "command": command,
        "status": status,
        "error": error,
    }


def text_before_status(report):
    """True when the report message starts with text before <status>; None when it has no <status>."""
    if not report or "<status>" not in report:
        return None
    return not report.lstrip().startswith("<status>")


def failure_status(error_text):
    return "denied" if DENIED.search(error_text or "") else "error"


@dataclasses.dataclass
class Job:
    cmd: list
    env: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class Skip:
    reason: str


@dataclasses.dataclass
class RunSpec:
    agent: str
    prompt: str
    tokens: tuple
    model: str
    cwd: str
    cfg_dir: str
    dry_run: bool


class Adapter:
    """One agent CLI. Subclasses set `cli`, `supported_tokens`, and implement the rest."""

    cli = ""
    supported_tokens = frozenset()

    def __init__(self, profile, bundle, model):
        self.profile = profile
        self.bundle = bundle
        self.model = model

    def preflight(self):
        """Raises AptError when something a run needs is missing."""

    def check_agents(self, agents):
        """Raises AptError when the bundle does not define one of the agents."""
        raise NotImplementedError

    def build_job(self, spec):
        """Returns a Job, or a Skip when the run needs a token this CLI cannot express."""
        unsupported = [t for t in spec.tokens
                       if t not in self.supported_tokens and t not in COMMON_TOKENS]
        if unsupported:
            return Skip(f"{self.cli} cannot apply Run Options token(s): {', '.join(unsupported)}")
        job = self.make_job(spec)
        if "no-go" in spec.tokens and isinstance(job, Job):
            job.env["PATH"] = path_without_go(job.env.get("PATH", os.environ.get("PATH", "")))
        return job

    def make_job(self, spec):
        raise NotImplementedError

    @staticmethod
    def normalize(log_path, agent):
        """Returns a dict with texts, tool_calls, report, report_found, cost_usd, errors,
        cli_version and events (the number of events parsed)."""
        raise NotImplementedError


def read_events(log_path):
    """Returns (events, unparseable_line_count); a missing log gives ([], 0)."""
    import json

    events, bad = [], 0
    try:
        with open(log_path) as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    bad += 1
                    continue
                if isinstance(ev, dict):
                    events.append(ev)
                else:
                    bad += 1
    except FileNotFoundError:
        pass
    return events, bad


def adapter_class(cli):
    from .antigravity import AntigravityAdapter
    from .claude import ClaudeAdapter
    from .pi import PiAdapter

    cls = {"agy": AntigravityAdapter, "claude": ClaudeAdapter, "pi": PiAdapter}.get(cli)
    if cls is None:
        raise AptError(f"unknown cli {cli!r}")
    return cls
