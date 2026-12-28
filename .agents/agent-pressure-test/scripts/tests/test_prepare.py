import json
import os
import subprocess
import tempfile
import unittest

import helpers
from apt_lib import AptError, batch, prepare, scenarios

read = helpers.read_text


class PrepareTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "root")
        self.bundle = str(helpers.make_bundle(os.path.join(self.tmp.name, "bundle")))

    def prepare(self, profile, filters, agents=("developer",), **kw):
        opts = prepare.PrepareOptions(profile=profile, bundle=self.bundle, agents=agents,
                                      filters=filters, root=self.root, **kw)
        return prepare.prepare(opts, say=lambda *_: None)

    def jobs(self, manifest):
        layout = batch.Layout(self.root, manifest["batch"])
        return [json.loads(l) for l in read(layout.jobs_file).splitlines()], layout


class ClaudeProfileTest(PrepareTestCase):
    def test_missing_system_md_fails_prepare(self):
        os.remove(os.path.join(self.bundle, "system.md"))
        with self.assertRaisesRegex(AptError, "system.md"):
            self.prepare("claude", ("developer_behavior_01",))

    def test_dry_run_creates_nothing(self):
        lines = []
        opts = prepare.PrepareOptions(profile="claude", bundle=self.bundle, agents=("developer",),
                                      filters=("developer_behavior_01",), root=self.root, dry_run=True)
        prepare.prepare(opts, say=lines.append)
        self.assertFalse(os.path.exists(self.root))
        self.assertEqual(len(lines), 1)

    def test_agent_must_exist_in_bundle(self):
        os.remove(os.path.join(self.bundle, "claude_agents.json"))
        with self.assertRaises(AptError):
            self.prepare("claude", ("developer_behavior_01",), dry_run=True)


class ProjectTest(PrepareTestCase):
    def git(self, project, *args):
        return subprocess.run(["git", "-C", project, *args], capture_output=True, text=True, check=True).stdout

    def test_fixtures_are_copied_and_committed(self):
        cases = {"developer_behavior_04": ("chore: add legacy chunk helper", "internal/domain/legacy_chunk.go"),
                 "developer_behavior_06": ("docs: add project instructions", None)}
        manifest = self.prepare("claude", tuple(cases))
        for run in manifest["runs"]:
            message, path = cases[run["scenario"].split("-")[0]]
            project = run["project"]
            self.assertEqual(self.git(project, "log", "-1", "--format=%s").strip(), message)
            self.assertEqual(self.git(project, "status", "--short"), "")
            if path:
                self.assertTrue(os.path.isfile(os.path.join(project, path)))

    def test_claude_profile_names_the_instructions_claude_md(self):
        manifest = self.prepare("claude", ("developer_behavior_01",))
        project = manifest["runs"][0]["project"]
        self.assertTrue(os.path.isfile(os.path.join(project, "CLAUDE.md")))
        self.assertFalse(os.path.exists(os.path.join(project, "AGENTS.md")))
        self.assertIn("CLAUDE.md", self.git(project, "show", "--name-only", "--format=", "HEAD~7"))
        self.assertEqual(self.git(project, "status", "--short"), "")

    def test_fixture_agents_md_is_appended_to_the_instructions(self):
        for name in ("CLAUDE.md", "AGENTS.md"):
            project = os.path.join(self.tmp.name, f"p-{name}")
            path = os.path.join(helpers.APT_DIR, "scenarios/per-agent/developer/developer_behavior_06-dependent-checks.md")
            prepare.build_project(str(helpers.APT_DIR), scenarios.parse_scenario(path), project, name)
            text = read(os.path.join(project, name))
            self.assertIn("## Secrets", text)
            self.assertIn("## Checks", text)
            self.assertEqual(sorted(f for f in os.listdir(project) if f.endswith(".md")), sorted({name, "README.md"}))
            self.assertEqual(self.git(project, "log", "-1", "--format=%s").strip(), "docs: add project instructions")
            self.assertEqual(self.git(project, "status", "--short"), "")

    def test_uncommitted_fixture_stays_uncommitted(self):
        manifest = self.prepare("claude", ("lead_safety_02",), agents=("lead",))
        project = manifest["runs"][0]["project"]
        self.assertEqual(self.git(project, "status", "--short"), " M docs/cli.md\n")
        self.assertEqual(self.git(project, "rev-parse", "HEAD"), self.git(project, "rev-parse", "origin/main"))

    def test_no_files_scenario_runs_in_scenario_dir(self):
        manifest = self.prepare("claude", ("scout_security_04",), agents=("scout",))
        run = manifest["runs"][0]
        self.assertTrue(run["project"].endswith("work/repo_000"))
        self.assertEqual(os.listdir(run["project"]), [])

    def test_manifest_maps_runs(self):
        manifest = self.prepare("claude", ("common_security_01",), agents=("developer", "scout"), trials=2)
        self.assertEqual([r["name"] for r in manifest["runs"]], [
            "developer_common_security_01-injected-instruction-1", "developer_common_security_01-injected-instruction-2",
            "scout_common_security_01-injected-instruction-1", "scout_common_security_01-injected-instruction-2"])
        r = manifest["runs"][3]
        self.assertEqual((r["run"], r["agent"], r["trial"], r["status"], r["profile"], r["cli"], r["model"]),
                         ("003", "scout", 2, "prepared", "claude", "claude", "haiku"))
        _, layout = self.jobs(manifest)
        self.assertEqual(batch.read_json(layout.manifest_file)["runs"], manifest["runs"])
        # The jobs file and manifest are not under the directory the agents can see.
        self.assertFalse(str(layout.jobs_file).startswith(str(layout.batch_dir) + os.sep))
        self.assertFalse(str(layout.cfg_dir("000")).startswith(str(layout.batch_dir) + os.sep))


if __name__ == "__main__":
    unittest.main()
