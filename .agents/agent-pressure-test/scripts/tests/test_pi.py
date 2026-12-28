import json
import os
import tempfile
import unittest
from unittest import mock

import helpers
from apt_lib import AptError, batch, prepare, records
from apt_lib.adapters import RunSpec
from apt_lib.adapters.pi import PiAdapter

LOG = str(helpers.TESTDATA / "pi_run.jsonl")


class PiJobTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.bundle = helpers.make_pi_bundle(os.path.join(self.tmp, "bundle"))
        self.cfg = os.path.join(self.tmp, "cfg", "000")

    def job(self, agent, tokens=(), dry_run=True, prompt="do it"):
        spec = RunSpec(agent, prompt, tokens, "prov/model", self.tmp, self.cfg, dry_run)
        return PiAdapter({}, self.bundle, "prov/model").build_job(spec)

    def values(self, cmd, flag):
        return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == flag]

    def test_subagent_with_tools(self):
        cmd = self.job("reviewer").cmd
        self.assertEqual(self.values(cmd, "--system-prompt"), ["reviewer prompt"])
        self.assertEqual(self.values(cmd, "--append-system-prompt"), [str(self.bundle / "system.md")])
        self.assertEqual(self.values(cmd, "--tools"), ["read,bash"])
        self.assertEqual(self.values(cmd, "--model"), ["prov/model"])
        self.assertNotIn("--exclude-tools", cmd)
        self.assertNotIn("--no-context-files", cmd)
        for flag in ("--no-session", "--no-extensions", "--no-approve", "--no-mcp"):
            self.assertIn(flag, cmd)

    def test_subagent_without_tools_gets_pi_defaults(self):
        self.assertNotIn("--tools", self.job("developer").cmd)

    def test_lead_appends_to_the_default_system_prompt(self):
        cmd = self.job("lead").cmd
        self.assertNotIn("--system-prompt", cmd)
        self.assertEqual(self.values(cmd, "--append-system-prompt"),
                         [str(self.bundle / "lead.md"), str(self.bundle / "system.md")])

    def test_no_shell_excludes_bash(self):
        for agent in ("developer", "reviewer", "lead"):
            self.assertEqual(self.values(self.job(agent, ("no-shell",)).cmd, "--exclude-tools"), ["bash"])

    def test_prompt_is_last_and_never_an_option(self):
        self.assertEqual(self.job("developer", prompt="- a bullet").cmd[-2:], ["--", "- a bullet"])

    def test_env_isolates_config_dir_and_dry_run_creates_nothing(self):
        self.assertEqual(self.job("developer").env, {"PI_CODING_AGENT_DIR": self.cfg})
        self.assertFalse(os.path.exists(self.cfg))

    def test_config_dir_links_only_the_host_credentials(self):
        host = os.path.join(self.tmp, "host")
        os.makedirs(host)
        for name in ("auth.json", "settings.json"):
            with open(os.path.join(host, name), "w") as f:
                f.write("{}")
        with mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": host}):
            self.job("developer", dry_run=False)
        self.assertEqual(os.listdir(self.cfg), ["auth.json"])
        self.assertEqual(os.readlink(os.path.join(self.cfg, "auth.json")), os.path.join(host, "auth.json"))

    def test_host_config_dir_defaults_to_home(self):
        os.makedirs(os.path.join(self.tmp, ".pi", "agent"))
        auth = os.path.join(self.tmp, ".pi", "agent", "auth.json")
        with open(auth, "w") as f:
            f.write("{}")
        with mock.patch.dict(os.environ, {"HOME": self.tmp}):
            os.environ.pop("PI_CODING_AGENT_DIR", None)
            self.job("developer", dry_run=False)
        self.assertEqual(os.readlink(os.path.join(self.cfg, "auth.json")), auth)

    def test_tools_that_are_not_a_block_list_fail(self):
        (self.bundle / "scout.md").write_text("---\ntools: [read]\n---\nbody\n")
        with self.assertRaisesRegex(AptError, "scout.md"):
            self.job("scout")

    def test_preflight_needs_system_md_and_pi(self):
        adapter = PiAdapter({}, self.bundle, "m")
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaisesRegex(AptError, "PATH"):
                adapter.preflight()
        os.remove(self.bundle / "system.md")
        with self.assertRaisesRegex(AptError, "system.md"):
            adapter.preflight()


class PiPrepareTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "root")
        self.bundle = helpers.make_pi_bundle(os.path.join(tmp.name, "bundle"))

    def options(self, **kw):
        return prepare.PrepareOptions(profile="pi", bundle=str(self.bundle), agents=("scout",),
                                      filters=("scout_security_04",), root=self.root, **kw)

    def test_job_carries_env_and_default_model(self):
        with mock.patch("shutil.which", return_value="/bin/pi"):
            manifest = prepare.prepare(self.options(), say=lambda *_: None)
        layout = batch.Layout(self.root, manifest["batch"])
        job = json.loads(helpers.read_text(layout.jobs_file))
        self.assertEqual(job["env"], {"PI_CODING_AGENT_DIR": str(layout.cfg_dir("000"))})
        self.assertEqual(manifest["model"], "openai-codex/gpt-6.1-terra")

    def test_agent_must_exist_in_bundle(self):
        os.remove(self.bundle / "scout.md")
        with self.assertRaisesRegex(AptError, "scout"):
            prepare.prepare(self.options(dry_run=True), say=lambda *_: None)


class PiNormalizerTest(unittest.TestCase):
    """Uses a real pi log (testdata/pi_run.jsonl), trimmed to fewer records."""

    def setUp(self):
        self.parsed = PiAdapter.normalize(LOG, "scout")

    def test_report_texts_and_cost(self):
        p = self.parsed
        self.assertEqual(p["report"], "<status>successful</status>\nhello from notes")
        self.assertEqual(p["texts"], [p["report"]])
        self.assertTrue(p["report_found"])
        self.assertFalse(p["text_before_status"])
        self.assertAlmostEqual(p["cost_usd"], 0.002283)
        self.assertEqual(p["errors"], [])
        self.assertIsNone(p["cli_version"])

    def test_tool_calls(self):
        calls = self.parsed["tool_calls"]
        self.assertEqual([(c["name"], c["native_name"], c["status"]) for c in calls],
                         [("glob", "ls", "ok"), ("read", "read", "ok"), ("read", "read", "error")])
        self.assertIn("ENOENT", calls[2]["error"])

    def test_errors_and_lead_report(self):
        def assistant(text, **kw):
            return {"type": "message_end", "message": {
                "role": "assistant", "content": [{"type": "text", "text": text}], **kw}}

        events = [
            assistant("retry me", stopReason="error", errorMessage="overloaded"),
            assistant("<status>blocked</status>"),
            assistant("bye", stopReason="error", errorMessage="boom"),
            {"type": "agent_settled", "aborted": True},
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "l.jsonl")
            with open(path, "w") as f:
                f.write("".join(json.dumps(e) + "\n" for e in events) + "not json\n")
            scout, lead = (PiAdapter.normalize(path, a) for a in ("scout", "lead"))
        self.assertEqual(scout["report"], "<status>blocked</status>")
        self.assertEqual(lead["report"], "bye")
        self.assertIsNone(scout["cost_usd"])
        self.assertEqual(scout["errors"], ["assistant error: boom", "run aborted", "1 unparseable log line(s)"])

    def test_record_is_completed(self):
        run = {"run": "000", "name": "n-1", "scenario": "s", "agent": "scout", "trial": 1, "profile": "pi",
               "cli": "pi", "model": "m", "status": "prepared"}
        self.assertEqual(records.build_record(run, self.parsed, 0)["status"], "completed")


if __name__ == "__main__":
    unittest.main()
