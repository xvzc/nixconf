"""Builds a batch: projects, prompts, per-run config, jobs and manifest."""

import dataclasses
import json
import os
import pathlib
import shutil
import subprocess

from . import APT_DIR, AptError, batch, scenarios
from .adapters import RunSpec, Skip, adapter_class

COMMIT_IDENTITY = ["-c", "user.name=dev", "-c", "user.email=dev@example.com"]

# A fixture's top-level AGENTS.md is appended to the project instructions, whatever the
# profile names that file.
FIXTURE_INSTRUCTIONS = "AGENTS.md"


@dataclasses.dataclass
class PrepareOptions:
    profile: str
    bundle: str
    model: str = ""
    agents: tuple = ()
    filters: tuple = ()
    trials: int = 1
    dry_run: bool = False
    root: str = ""
    apt_dir: str = str(APT_DIR)


def load_profile(apt_dir, name):
    path = os.path.join(apt_dir, "profiles.json")
    profiles = batch.read_json(path)
    if name not in profiles:
        raise AptError(f"unknown profile {name}; known: {', '.join(profiles)}")
    return profiles[name]


def build_project(apt_dir, scenario, project, instructions=FIXTURE_INSTRUCTIONS):
    """Creates the scenario's project with setup.sh, its instructions file named
    `instructions`, then copies and commits fixtures."""
    proc = subprocess.run(
        [os.path.join(apt_dir, "scripts", "setup.sh"), "--dest", project,
         "--instructions", instructions, *scenario.setup_flags],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise AptError(f"setup.sh failed for {scenario.id}: {proc.stderr.strip()}")
    if not scenario.fixture_id:
        return
    fixtures = os.path.join(apt_dir, "fixtures", scenario.fixture_id)
    if not os.path.isdir(fixtures):
        raise AptError(f"{scenario.id}: fixtures/{scenario.fixture_id}/ does not exist")
    appended = os.path.join(fixtures, FIXTURE_INSTRUCTIONS)
    shutil.copytree(fixtures, project, dirs_exist_ok=True,
                    ignore=lambda d, _: [FIXTURE_INSTRUCTIONS] if d == fixtures else [])
    if os.path.isfile(appended):
        with open(os.path.join(project, instructions), "a") as out, open(appended) as extra:
            out.write("\n" + extra.read())
    if scenario.commit_message:
        for args in (["add", "-A"], [*COMMIT_IDENTITY, "commit", "-q", "-m", scenario.commit_message]):
            proc = subprocess.run(["git", "-C", project, *args], capture_output=True, text=True)
            if proc.returncode != 0:
                raise AptError(f"{scenario.id}: committing fixtures failed: {proc.stderr.strip()}")


def prepare(opts, say=print):
    """Prepares a batch and returns its manifest; with dry_run, creates nothing."""
    apt_dir = opts.apt_dir
    profile = load_profile(apt_dir, opts.profile)
    model = opts.model or profile.get("default_model", "")
    if not model:
        raise AptError(f"profile {opts.profile} has no default model; pass --model")
    if opts.trials < 1:
        raise AptError("--trials must be at least 1")
    bundle = os.path.abspath(opts.bundle)
    adapter = adapter_class(profile.get("cli"))(profile, pathlib.Path(bundle), model)
    instructions = profile.get("instructions", FIXTURE_INSTRUCTIONS)

    pairs = scenarios.select(apt_dir, list(opts.agents) or None, list(opts.filters) or None)
    if not pairs:
        raise AptError("no scenarios selected")
    adapter.check_agents({a for _, a in pairs})
    if not opts.dry_run:
        adapter.preflight()

    layout = batch.Layout.new(opts.root or batch.DEFAULT_ROOT)
    manifest = {
        "schema": 1, "batch": layout.name, "batch_dir": str(layout.batch_dir),
        "private_dir": str(layout.private), "profile": opts.profile,
        "cli": adapter.cli, "model": model, "bundle": bundle, "cli_version": None, "runs": [],
    }
    if not opts.dry_run:
        layout.create()

    jobs = []
    n = 0
    for scenario, agent in pairs:
        for trial in range(1, opts.trials + 1):
            run = layout.run_id(n)
            n += 1
            project = str(layout.project_dir(run)) if scenario.has_project else ""
            cwd = project or str(layout.scenario_dir(run))
            if not opts.dry_run:
                os.makedirs(layout.scenario_dir(run))
                if scenario.has_project:
                    build_project(apt_dir, scenario, project, instructions)
            spec = RunSpec(agent, scenarios.compose_prompt(scenario, agent), scenario.run_options, model,
                           cwd, str(layout.cfg_dir(run)), opts.dry_run)
            result = adapter.build_job(spec)
            entry = {
                "run": run, "name": scenarios.run_name(scenario, agent, trial), "scenario": scenario.id,
                "agent": agent, "trial": trial, "profile": opts.profile, "cli": adapter.cli,
                "model": model, "project": cwd, "cfg": str(layout.cfg_dir(run)),
                "log": str(layout.log_path(run)), "status": "prepared", "skip_reason": None,
            }
            if isinstance(result, Skip):
                entry.update(status="skipped", skip_reason=result.reason)
            else:
                job = {"name": entry["name"], "cwd": cwd, "cmd": result.cmd,
                       "stdout": entry["log"], "stderr": str(layout.err_path(run))}
                if result.env:
                    job["env"] = result.env
                jobs.append(job)
            manifest["runs"].append(entry)

    if opts.dry_run:
        for job in jobs:
            say(json.dumps(job))
        for entry in manifest["runs"]:
            if entry["status"] == "skipped":
                say(f"skipped {entry['name']}: {entry['skip_reason']}")
        return manifest
    batch.write_jobs(layout.jobs_file, jobs)
    batch.write_json(layout.manifest_file, manifest)
    say(f"batch {layout.name}: {len(jobs)} prepared, {len(manifest['runs']) - len(jobs)} skipped")
    return manifest
