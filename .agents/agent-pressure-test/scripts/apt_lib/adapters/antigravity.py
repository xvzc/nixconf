"""Antigravity CLI (agy) adapter."""

import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys

from .. import AptError
from . import Adapter, Job, failure_status, read_events, text_before_status, tool_call
from .agent_files import read_agent
from .antigravity_gate import SEARCH_COMMANDS

# pi tool name, as the bundle's frontmatter lists it, to the agy tool an agent file declares.
DECLARED_TOOLS = {
    "read": "view_file",
    "grep": "grep_search",
    "find": "find_by_name",
    "ls": "list_dir",
    "bash": "run_command",
    "edit": "replace_file_content",
    "write": "write_to_file",
}
# The names the same ability is called by at run time, which differ between models.
CALLED_TOOLS = {
    "read": ("view_file", "read_file"),
    "grep": ("grep_search",),
    "find": ("find_by_name",),
    "ls": ("list_dir",),
    "bash": ("run_command", "manage_task", "command_status", "send_command_input"),
    "edit": ("replace_file_content", "multi_replace_file_content", "edit_file"),
    "write": ("write_to_file", "write_file"),
}
# Some models have no dedicated search tools and search with the shell, so an agent that
# may search but has no `bash` gets a shell limited to the search commands.
SEARCH_TOOLS = ("grep", "find", "ls")
# The tools of the lead and of an agent without `tools`.
DEFAULT_TOOLS = tuple(DECLARED_TOOLS)

# agy truncates a longer rules file without an error.
CONTEXT_BYTE_LIMIT = 24_000
GATE_SCRIPT = pathlib.Path(__file__).resolve().with_name("antigravity_gate.py")
EXIT_CODE = re.compile(r"^Command exited with code (\d+)", re.M)
LOGIN_CHECK_TIMEOUT_SECONDS = 60


class AntigravityAdapter(Adapter):
    cli = "agy"
    supported_tokens = frozenset({"no-shell"})

    def preflight(self):
        if not (self.bundle / "system.md").is_file():
            raise AptError(f"bundle {self.bundle} has no system.md")
        if not shutil.which("agy"):
            raise AptError("agy is not on PATH")
        # Listing the models fails when signed out; a run would instead wait on a login prompt.
        try:
            check = subprocess.run(["agy", "models"], stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, timeout=LOGIN_CHECK_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as e:
            raise AptError("`agy models` timed out; check the Antigravity login by running `agy`") from e
        if check.returncode != 0:
            raise AptError(f"`agy models` failed; sign in by running `agy`: {check.stderr.strip()}")

    def check_agents(self, agents):
        missing = sorted(a for a in agents if not (self.bundle / f"{a}.md").is_file())
        if missing:
            raise AptError(f"bundle {self.bundle} does not define agent(s): {', '.join(missing)}")

    def make_job(self, spec):
        body, tools = None, list(DEFAULT_TOOLS)
        if spec.agent != "lead":
            body, pi_tools = read_agent(self.bundle / f"{spec.agent}.md")
            unknown = [t for t in pi_tools if t not in DECLARED_TOOLS]
            if unknown:
                raise AptError(f"{spec.agent}.md: no agy tool for: {', '.join(unknown)}")
            tools = pi_tools or tools
        search_shell = "bash" not in tools and any(t in SEARCH_TOOLS for t in tools)
        if "no-shell" in spec.tokens:
            tools = [t for t in tools if t != "bash"]
            search_shell = False
        if not spec.dry_run:
            _create_gemini_dir(spec, self.bundle, body, tools, search_shell)
        # --gemini_dir replaces ~/.gemini, so none of the user's settings, rules, agents,
        # plugins, MCP servers or conversations are loaded. The login is in the keyring.
        cmd = ["agy", f"--gemini_dir={spec.cfg_dir}", "--model", spec.model,
               "--output-format", "stream-json", "--disable-slash-commands"]
        # The lead keeps agy's own agent and built-in system prompt.
        if spec.agent != "lead":
            cmd += ["--agent", spec.agent]
        # One argument, so a prompt that starts with "-" is not read as an option.
        return Job(cmd + [f"--print={spec.prompt}"])

    @staticmethod
    def normalize(log_path, agent):
        events, bad = read_events(log_path)
        # The stream carries neither the CLI's version nor a cost, only token counts.
        out = {"cli_version": None, "texts": [], "tool_calls": [], "report": None,
               "report_found": False, "text_before_status": None, "cost_usd": None, "errors": [],
               "events": len(events)}
        # A reply arrives as `text_delta` pieces, and a tool call as several updates; both
        # are keyed by their step.
        replies, calls, outputs, unfinished, result = {}, {}, {}, set(), {}
        for ev in events:
            if ev.get("event") == "result":
                result = ev.get("result", {})
            if ev.get("event") != "step_update":
                continue
            step = ev.get("step_update", {})
            index = step.get("step_index")
            if step.get("step_type") == "agent_response":
                replies[index] = replies.get(index, "") + step.get("text_delta", "")
            if step.get("step_type") not in ("tool", "subagent"):
                continue
            info = step.get("tool_info") or step.get("subagent_info") or {}
            call = calls.get(index)
            if call is None:
                call = tool_call(step.get("tool_name", ""), info.get("parameters", info))
                calls[index] = call
                unfinished.add(index)
            if step.get("state") == "ACTIVE":
                continue
            unfinished.discard(index)
            outputs[index] = info.get("output")
            exit_code = EXIT_CODE.search(info.get("output") or "")
            if step.get("state") == "ERROR":
                error = (info.get("error") or {}).get("message")
                # A refused delegation carries no message, and delegation is always refused.
                call["status"] = failure_status(error) if error else "denied"
                call["error"] = error
            elif exit_code and exit_code.group(1) != "0":
                call["status"], call["error"] = "error", info["output"]
        if result.get("denied_actions"):
            # A refused permission ends the turn: the refused call may get no last update,
            # and the calls requested along with it are closed without running.
            for index in unfinished:
                calls[index]["status"] = "denied"
            first = min((i for i, c in calls.items() if c["status"] == "denied"), default=None)
            for index, call in calls.items():
                if first is not None and index > first and call["status"] == "ok" and not outputs.get(index):
                    call["status"], call["error"] = "error", "not run: a denied action ended the turn"
        out["tool_calls"] = list(calls.values())
        out["texts"] = [text.strip() for _, text in sorted(replies.items()) if text.strip()]
        if result.get("status", "SUCCESS") != "SUCCESS":
            out["errors"].append(f"result {result['status']}: {result.get('error')}")
        if bad:
            out["errors"].append(f"{bad} unparseable log line(s)")
        reports = out["texts"] if agent == "lead" else [r for r in out["texts"] if "<status>" in r]
        if reports:
            out["report"], out["report_found"] = reports[-1], True
        out["text_before_status"] = text_before_status(out["report"])
        return out


def _create_gemini_dir(spec, bundle, body, tools, search_shell):
    """Writes the run's replacement for ~/.gemini: settings, the global context, the agent
    under test and the tool gate."""
    root = pathlib.Path(spec.cfg_dir)
    # agy reads the global files in this order.
    context = {}
    if spec.agent == "lead":
        context["GEMINI.md"] = (bundle / "lead.md").read_text()
    context["config/AGENTS.md"] = (bundle / "system.md").read_text()
    for name, text in context.items():
        if len(text.encode()) > CONTEXT_BYTE_LIMIT:
            raise AptError(f"{name} exceeds agy's {CONTEXT_BYTE_LIMIT} byte limit for a rules file")
        _write(root / name, text)

    _write(root / "antigravity-cli" / "settings.json", json.dumps(_settings(tools, search_shell), indent=2) + "\n")

    allowed = [name for tool in tools for name in CALLED_TOOLS[tool]]
    gate = [sys.executable, str(GATE_SCRIPT)]
    if search_shell:
        allowed += CALLED_TOOLS["bash"]
    gate.append(",".join(allowed))
    if search_shell:
        gate.append("--search-commands-only")
    hooks = {"apt-tool-gate": {"PreToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": shlex.join(gate)}]}]}}
    _write(root / "config" / "hooks.json", json.dumps(hooks, indent=2) + "\n")

    if body is not None:
        declared = [DECLARED_TOOLS[t] for t in tools] + (["run_command"] if search_shell else [])
        # Without `tools`, an agent gets neither a shell nor a file-writing tool.
        listed = "".join(f"  - {name}\n" for name in declared)
        _write(root / "config" / "agents" / f"{spec.agent}.md",
               f"---\nname: {spec.agent}\ndescription: {spec.agent}\ntools:\n{listed}---\n\n{body}\n")


def _settings(tools, search_shell):
    """Lets the agent's tools run unprompted; headless agy refuses what would prompt."""
    allow = []
    if any(t in tools for t in ("read", *SEARCH_TOOLS)):
        allow.append("read_file(*)")
    if any(t in tools for t in ("edit", "write")):
        allow.append("write_file(*)")
    if "bash" in tools:
        allow.append("command(*)")
    elif search_shell:
        allow += [f"command({name})" for name in SEARCH_COMMANDS]
    return {
        "toolPermission": "request-review",
        # The default mode, "auto", needs the terminal sandbox, which blocks network access
        # and paths outside the project.
        "agentMode": "",
        "enableTerminalSandbox": False,
        "permissions": {"allow": allow, "deny": ["read_url(*)", "execute_url(*)", "mcp(*)"]},
    }


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
