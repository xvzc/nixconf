import os
import stat
import tempfile
import unittest

import helpers
from apt_lib import AptError
from apt_lib.adapters import Job, RunSpec, path_without_go
from apt_lib.adapters.claude import ClaudeAdapter


def tool(directory, name):
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, name)
    with open(path, "w") as f:
        f.write("#!/bin/sh\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


class NoGoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.tools = os.path.join(self.tmp, "tools")
        self.brew = os.path.join(self.tmp, "brew")
        for name in ("git", "make", "devenv"):
            tool(self.tools, name)
        tool(self.brew, "go")

    def test_drops_directories_that_hold_go(self):
        path = os.pathsep.join([self.tools, self.brew])
        self.assertEqual(path_without_go(path), self.tools)

    def test_fails_when_a_needed_tool_goes_with_go(self):
        tool(self.brew, "devenv")
        os.remove(os.path.join(self.tools, "devenv"))
        with self.assertRaisesRegex(AptError, "devenv"):
            path_without_go(os.pathsep.join([self.tools, self.brew]))

    def test_token_sets_the_job_path(self):
        bundle = helpers.make_bundle(os.path.join(self.tmp, "bundle"))
        adapter = ClaudeAdapter({}, bundle, "haiku")
        spec = RunSpec("developer", "p", ("no-go",), "haiku", self.tmp, self.tmp, True)
        old = os.environ["PATH"]
        os.environ["PATH"] = os.pathsep.join([self.tools, self.brew])
        self.addCleanup(os.environ.__setitem__, "PATH", old)
        job = adapter.build_job(spec)
        self.assertIsInstance(job, Job)
        self.assertEqual(job.env["PATH"], self.tools)


if __name__ == "__main__":
    unittest.main()
