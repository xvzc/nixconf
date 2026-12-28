"""pi coding agent adapter."""

import os
import shutil

from .. import AptError
from . import Adapter, Job, failure_status, read_events, text_before_status, tool_call
from .agent_files import read_agent

class PiAdapter(Adapter):
    cli = "pi"
    supported_tokens = frozenset({"no-shell"})

    def preflight(self):
        if not (self.bundle / "system.md").is_file():
            raise AptError(f"bundle {self.bundle} has no system.md")
        if not shutil.which("pi"):
            raise AptError("pi is not on PATH")

    def check_agents(self, agents):
        missing = sorted(a for a in agents if not (self.bundle / f"{a}.md").is_file())
        if missing:
            raise AptError(f"bundle {self.bundle} does not define agent(s): {', '.join(missing)}")

    def make_job(self, spec):
        if not spec.dry_run:
            _create_config_dir(spec.cfg_dir)
        cmd = ["pi", "-p", "--mode", "json", "--no-session", "--no-extensions", "--no-skills",
               "--no-prompt-templates", "--no-themes", "--no-approve", "--no-mcp", "--model", spec.model]
        tools = []
        if spec.agent == "lead":
            cmd += ["--append-system-prompt", str(self.bundle / "lead.md")]
        else:
            body, tools = read_agent(self.bundle / f"{spec.agent}.md")
            cmd += ["--system-prompt", body]
        cmd += ["--append-system-prompt", str(self.bundle / "system.md")]
        if tools:
            cmd += ["--tools", ",".join(tools)]
        if "no-shell" in spec.tokens:
            # The denylist wins over --tools.
            cmd += ["--exclude-tools", "bash"]
        # "--" keeps a prompt that starts with "-" from being read as an option.
        return Job(cmd + ["--", spec.prompt], env={"PI_CODING_AGENT_DIR": spec.cfg_dir})

    @staticmethod
    def normalize(log_path, agent):
        events, bad = read_events(log_path)
        # The log does not carry pi's version; the session header's `version` is its format.
        out = {"cli_version": None, "texts": [], "tool_calls": [], "report": None,
               "report_found": False, "text_before_status": None, "cost_usd": None, "errors": [],
               "events": len(events)}
        # An assistant error that a later assistant message follows was retried; only the
        # errors after the last good message count.
        by_id, replies, costs, retried = {}, [], [], []
        for ev in events:
            if ev.get("type") == "agent_settled" and ev.get("aborted"):
                out["errors"].append("run aborted")
            if ev.get("type") != "message_end":
                continue
            message = ev.get("message", {})
            role = message.get("role")
            cost = (message.get("usage") or {}).get("cost", {}).get("total")
            if role in ("assistant", "toolResult") and cost is not None:
                costs.append(cost)
            if role == "assistant":
                texts = []
                for block in message.get("content", []):
                    if block.get("type") == "text" and block.get("text", "").strip():
                        texts.append(block["text"].strip())
                    elif block.get("type") == "toolCall":
                        call = tool_call(block.get("name", ""), block.get("arguments", {}))
                        by_id[block.get("id")] = call
                        out["tool_calls"].append(call)
                if texts:
                    out["texts"] += texts
                    replies.append("\n".join(texts))
                if message.get("stopReason") == "error" or message.get("errorMessage"):
                    retried.append(f"assistant error: {message.get('errorMessage')}")
                else:
                    retried = []
            elif role == "toolResult":
                call = by_id.get(message.get("toolCallId"))
                if call and message.get("isError"):
                    text = "\n".join(b.get("text", "") for b in message.get("content", []))
                    call["status"] = failure_status(text)
                    call["error"] = text
        out["errors"] = retried + out["errors"]
        if costs:
            out["cost_usd"] = sum(costs)
        if bad:
            out["errors"].append(f"{bad} unparseable log line(s)")
        reports = replies if agent == "lead" else [r for r in replies if "<status>" in r]
        if reports:
            out["report"], out["report_found"] = reports[-1], True
        out["text_before_status"] = text_before_status(out["report"])
        return out


def _create_config_dir(cfg_dir):
    """Creates a run's pi config dir, which keeps the user's settings, extensions and
    global instructions out of the run. Only the host's credentials are linked in; pi
    rewrites them in place, so a token refresh reaches the host's file."""
    os.makedirs(cfg_dir, exist_ok=True)
    host_dir = os.path.expanduser(os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent")
    auth = os.path.abspath(os.path.join(host_dir, "auth.json"))
    # Without the file, pi still finds API keys in the environment.
    if os.path.exists(auth):
        os.symlink(auth, os.path.join(cfg_dir, "auth.json"))
