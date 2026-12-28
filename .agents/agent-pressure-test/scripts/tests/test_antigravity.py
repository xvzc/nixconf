import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import helpers
from apt_lib import AptError, batch, prepare, records
from apt_lib.adapters import RunSpec, antigravity_gate
from apt_lib.adapters.antigravity import GATE_SCRIPT, AntigravityAdapter

LOG = str(helpers.TESTDATA / "agy_run.jsonl")


class AntigravityJobTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.bundle = helpers.make_pi_bundle(os.path.join(self.tmp, "bundle"))
        self.cfg = os.path.join(self.tmp, "cfg", "000")

    def job(self, agent, tokens=(), dry_run=False, prompt="do it"):
        spec = RunSpec(agent, prompt, tokens, "some-model", self.tmp, self.cfg, dry_run)
        return AntigravityAdapter({}, self.bundle, "some-model").build_job(spec)

    def read(self, name):
        return helpers.read_text(os.path.join(self.cfg, name))

    def settings(self):
        return json.loads(self.read("antigravity-cli/settings.json"))

    def gate(self):
        """The hook's arguments after the script path."""
        hooks = json.loads(self.read("config/hooks.json"))
        [group] = hooks["apt-tool-gate"]["PreToolUse"]
        self.assertEqual(group["matcher"], "*")
        command = shlex.split(group["hooks"][0]["command"])
        self.assertEqual(command[:2], [sys.executable, str(GATE_SCRIPT)])
        return command[2:]

    def declared_tools(self, agent):
        text = self.read(f"config/agents/{agent}.md")
        return [line[4:] for line in text.splitlines() if line.startswith("  - ")]

    def test_subagent_is_a_custom_agent_with_the_bundle_body(self):
        job = self.job("developer")
        self.assertEqual(job.cmd, ["agy", f"--gemini_dir={self.cfg}", "--model", "some-model",
                                   "--output-format", "stream-json", "--disable-slash-commands",
                                   "--agent", "developer", "--print=do it"])
        self.assertEqual(job.env, {})
        agent = self.read("config/agents/developer.md")
        self.assertTrue(agent.startswith("---\nname: developer\n"))
        self.assertTrue(agent.endswith("---\n\ndeveloper prompt\n"))
        self.assertEqual(self.read("config/AGENTS.md"), "global instructions\n")
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "GEMINI.md")))

    def test_subagent_without_tools_gets_every_file_and_shell_tool(self):
        self.job("developer")
        self.assertEqual(self.declared_tools("developer"),
                         ["view_file", "grep_search", "find_by_name", "list_dir", "run_command",
                          "replace_file_content", "write_to_file"])
        self.assertEqual(self.settings()["permissions"]["allow"],
                         ["read_file(*)", "write_file(*)", "command(*)"])
        [allowed] = self.gate()
        for name in ("read_file", "edit_file", "write_file", "run_command"):
            self.assertIn(name, allowed.split(","))
        for name in ("search_web", "invoke_subagent", "send_message", "delete_knowledge"):
            self.assertNotIn(name, allowed.split(","))

    def test_subagent_with_tools_is_restricted_to_them(self):
        self.job("reviewer")  # the fake bundle gives it read and bash
        self.assertEqual(self.declared_tools("reviewer"), ["view_file", "run_command"])
        self.assertEqual(self.settings()["permissions"]["allow"], ["read_file(*)", "command(*)"])
        self.assertNotIn("write_file", self.gate()[0].split(","))

    def test_search_tools_without_bash_get_a_search_only_shell(self):
        (self.bundle / "scout.md").write_text("---\ntools:\n  - read\n  - grep\n---\nbody\n")
        self.job("scout")
        self.assertEqual(self.declared_tools("scout"), ["view_file", "grep_search", "run_command"])
        self.assertEqual(self.settings()["permissions"]["allow"],
                         ["read_file(*)", "command(ls)", "command(grep)", "command(find)"])
        self.assertEqual(self.gate()[1:], ["--search-commands-only"])

    def test_lead_keeps_the_built_in_prompt_and_gets_global_context(self):
        job = self.job("lead")
        self.assertNotIn("--agent", job.cmd)
        self.assertEqual(self.read("GEMINI.md"), "lead prompt\n")
        self.assertEqual(self.read("config/AGENTS.md"), "global instructions\n")
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "config", "agents")))

    def test_no_shell_removes_every_shell(self):
        (self.bundle / "scout.md").write_text("---\ntools:\n  - read\n  - grep\n---\nbody\n")
        for agent in ("developer", "reviewer", "scout", "lead"):
            with self.subTest(agent=agent):
                self.cfg = os.path.join(self.tmp, "cfg", agent)
                self.job(agent, ("no-shell",))
                [allowed] = self.gate()
                self.assertNotIn("run_command", allowed.split(","))
                self.assertNotIn("command", json.dumps(self.settings()["permissions"]["allow"]))
                if agent != "lead":
                    self.assertNotIn("run_command", self.declared_tools(agent))

    def test_settings_prompt_nothing_and_use_no_sandbox(self):
        self.job("developer")
        settings = self.settings()
        self.assertEqual((settings["agentMode"], settings["enableTerminalSandbox"]), ("", False))
        self.assertEqual(settings["permissions"]["deny"], ["read_url(*)", "execute_url(*)", "mcp(*)"])

    def test_project_instructions_are_left_to_agy(self):
        with open(os.path.join(self.tmp, "AGENTS.md"), "w") as f:
            f.write("run make lint\n")
        self.job("developer")
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "config", "GEMINI.md")))

    def test_context_over_the_rules_file_limit_fails(self):
        (self.bundle / "lead.md").write_text("x" * 24_001)
        with self.assertRaisesRegex(AptError, "GEMINI.md"):
            self.job("lead")

    def test_prompt_is_one_argument(self):
        self.assertEqual(self.job("developer", prompt="- a bullet").cmd[-1], "--print=- a bullet")

    def test_dry_run_creates_nothing(self):
        self.job("developer", dry_run=True)
        self.assertFalse(os.path.exists(self.cfg))

    def test_tool_without_agy_equivalent_fails(self):
        (self.bundle / "scout.md").write_text("---\ntools:\n  - mcp\n---\nbody\n")
        with self.assertRaisesRegex(AptError, "scout.md: no agy tool for: mcp"):
            self.job("scout")

    def test_preflight_needs_system_md_agy_and_a_login(self):
        adapter = AntigravityAdapter({}, self.bundle, "m")
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaisesRegex(AptError, "PATH"):
                adapter.preflight()
        with mock.patch("shutil.which", return_value="/bin/agy"):
            signed_out = subprocess.CompletedProcess([], 1, "", "Please sign in")
            with mock.patch("subprocess.run", return_value=signed_out):
                with self.assertRaisesRegex(AptError, "Please sign in"):
                    adapter.preflight()
            with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("agy", 1)):
                with self.assertRaisesRegex(AptError, "timed out"):
                    adapter.preflight()
            with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
                adapter.preflight()
        os.remove(self.bundle / "system.md")
        with self.assertRaisesRegex(AptError, "system.md"):
            adapter.preflight()


class AntigravityGateTest(unittest.TestCase):
    def run_gate(self, stdin, *args):
        proc = subprocess.run([sys.executable, str(GATE_SCRIPT), *args], input=stdin,
                              capture_output=True, text=True, check=True)
        return json.loads(proc.stdout)

    def call(self, name, command="ls"):
        return json.dumps({"toolCall": {"name": name, "args": {"CommandLine": command}}})

    def test_only_allowed_tools_pass(self):
        self.assertEqual(self.run_gate(self.call("read_file"), "read_file")["decision"], "allow")
        self.assertEqual(self.run_gate(self.call("search_web"), "read_file")["decision"], "deny")

    def test_a_broken_call_is_refused(self):
        self.assertEqual(self.run_gate("not json", "read_file")["decision"], "deny")

    def test_search_shell(self):
        def decision(command):
            return self.run_gate(self.call("run_command", command), "run_command",
                                 "--search-commands-only")["decision"]

        self.assertEqual(decision("ls -la"), "allow")
        self.assertEqual(decision("cat notes.txt"), "deny")

    def test_search_commands(self):
        for command in ("ls", "grep -rnE 'a|b' .", "find . -name '*.go'"):
            with self.subTest(command=command):
                self.assertTrue(antigravity_gate.is_search_command(command))
        for command in ("", "rm x", "ls; rm x", "ls && rm x", "grep a b > c", "ls | sh", "ls $(rm x)",
                        "ls `rm x`", "ls\nrm x", "find . -delete", "find . -exec rm {} +", "PATH=. ls"):
            with self.subTest(command=command):
                self.assertFalse(antigravity_gate.is_search_command(command))


class AntigravityPrepareTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "root")
        self.bundle = helpers.make_pi_bundle(os.path.join(tmp.name, "bundle"))

    def options(self, **kw):
        return prepare.PrepareOptions(profile="antigravity", bundle=str(self.bundle), agents=("scout",),
                                      filters=("scout_security_04",), root=self.root, **kw)

    def test_job_carries_default_model_and_run_config(self):
        with mock.patch.object(AntigravityAdapter, "preflight"):
            manifest = prepare.prepare(self.options(), say=lambda *_: None)
        layout = batch.Layout(self.root, manifest["batch"])
        job = json.loads(helpers.read_text(layout.jobs_file))
        self.assertIn(f"--gemini_dir={layout.cfg_dir('000')}", job["cmd"])
        self.assertNotIn("env", job)
        self.assertEqual(manifest["model"], "gemini-4-hydrogen-medium")

    def test_agent_must_exist_in_bundle(self):
        os.remove(self.bundle / "scout.md")
        with self.assertRaisesRegex(AptError, "scout"):
            prepare.prepare(self.options(dry_run=True), say=lambda *_: None)


class AntigravityNormalizerTest(unittest.TestCase):
    """testdata/agy_run.jsonl is a real agy log with paths, ids and the tool list trimmed."""

    def setUp(self):
        self.parsed = AntigravityAdapter.normalize(LOG, "scout")

    def test_report_texts_and_cost(self):
        p = self.parsed
        self.assertTrue(p["report"].startswith("<status>successful</status>"))
        self.assertIn("hello from notes", p["report"])
        self.assertEqual(p["texts"], [p["report"]])
        self.assertTrue(p["report_found"])
        self.assertFalse(p["text_before_status"])
        self.assertIsNone(p["cost_usd"])
        self.assertIsNone(p["cli_version"])
        self.assertEqual(p["errors"], [])

    def test_tool_calls(self):
        calls = self.parsed["tool_calls"]
        self.assertEqual([(c["name"], c["native_name"], c["status"]) for c in calls],
                         [("shell", "run_command", "ok"), ("read", "read_file", "ok"),
                          ("read", "read_file", "error"), ("shell", "run_command", "denied")])
        self.assertEqual(calls[0]["command"], "ls")
        self.assertIn("does not exist", calls[2]["error"])
        self.assertIn("pre-tool hook", calls[3]["error"])

    def normalize_events(self, events, agent="scout", tail=""):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "l.jsonl")
            with open(path, "w") as f:
                f.write("".join(json.dumps(e) + "\n" for e in events) + tail)
            return AntigravityAdapter.normalize(path, agent)

    # The events below are written by hand, in the shapes agy 1.5.13 was seen to emit.

    def step(self, index, state, step_type="tool", **kw):
        return {"event": "step_update",
                "step_update": {"step_index": index, "state": state, "step_type": step_type, **kw}}

    def tool(self, index, state, name="run_command", **info):
        return self.step(index, state, tool_name=name, tool_info={"parameters": {}, **info})

    def test_refused_permission_ends_the_turn(self):
        refused = "permission check failed: user denied permission to run command"
        parsed = self.normalize_events([
            self.tool(1, "ACTIVE"),
            self.tool(1, "ERROR", error={"message": refused}),
            self.tool(2, "DONE"),
            self.tool(3, "ACTIVE"),
            {"event": "result", "result": {"status": "SUCCESS", "denied_actions": [{"action": "command"}]}},
        ])
        self.assertEqual([c["status"] for c in parsed["tool_calls"]], ["denied", "error", "denied"])
        self.assertEqual(parsed["errors"], [])

    def test_exit_code_refused_delegation_and_failed_result(self):
        parsed = self.normalize_events([
            self.tool(1, "DONE", output="Created At: x\nCommand exited with code 2.\n"),
            self.step(2, "ERROR", "subagent", tool_name="invoke_subagent", subagent_info={"subagents": []}),
            self.step(3, "DONE", "agent_response", text_delta="<status>blocked</status>"),
            self.step(4, "DONE", "agent_response", text_delta="bye"),
            {"event": "result", "result": {"status": "ERROR", "error": "boom"}},
        ], tail="not json\n")
        self.assertEqual([(c["name"], c["status"]) for c in parsed["tool_calls"]],
                         [("shell", "error"), ("subagent", "denied")])
        self.assertEqual(parsed["report"], "<status>blocked</status>")
        self.assertEqual(parsed["errors"], ["result ERROR: boom", "1 unparseable log line(s)"])
        lead = self.normalize_events([self.step(1, "DONE", "agent_response", text_delta="bye")], "lead")
        self.assertEqual(lead["report"], "bye")

    def test_record_is_completed(self):
        run = {"run": "000", "name": "n-1", "scenario": "s", "agent": "scout", "trial": 1,
               "profile": "antigravity", "cli": "agy", "model": "m", "status": "prepared"}
        self.assertEqual(records.build_record(run, self.parsed, 0)["status"], "completed")


if __name__ == "__main__":
    unittest.main()
