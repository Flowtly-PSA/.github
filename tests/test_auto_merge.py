"""Runs the auto-merge workflow's own two steps, taken from the file, against a made-up GitHub.

The first case is flowtly-global#1205: auto-merge is on, a push replaces the run, and the pull
request has left the open state by the time the new run reads the runs on its head. The others are
.github#27: the job arms native auto-merge and ends, and never sleeps for CI.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/dependabot-auto-merge.yml"
STEPS = {s.get("name"): s for s in yaml.safe_load(WORKFLOW.read_text())["jobs"]["auto-merge"]["steps"]}
ENABLE, DEPLOY = STEPS["Enable auto-merge"], STEPS["Deploy after the merge"]

BOT = "github-actions[bot]"
PUSH = "on:\n  push:\n    branches: [main]\n  workflow_dispatch:\n"
WORKFLOWS = {"tag-release.yml": PUSH, "ci.yml": PUSH}

# Stands in for `gh`. The pull request leaves the open state at the first read of the runs on its
# head. An unknown call fails, so a new call in the workflow shows here.
FAKE_GH = r'''
import base64, json, os, re, subprocess, sys
from pathlib import Path
root = Path(os.environ["FAKE"])
world = json.loads((root / "world.json").read_text())
left, log = root / "left", root / "dispatched"
args = sys.argv[1:]

def answer(data):
    if "--jq" not in args:
        print(json.dumps(data)); sys.exit(0)
    sys.exit(subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=json.dumps(data), text=True).returncode)

if args[:2] == ["workflow", "run"]:
    with log.open("a") as f:
        f.write(args[2] + "\n")
    sys.exit(0)
if args[:2] == ["pr", "merge"]:
    if world.get("refuse"):
        sys.exit(world["refuse"])
    with (root / "merged_calls").open("a") as f:
        f.write(" ".join(args) + "\n")
    sys.exit(0)
if args[:2] == ["pr", "view"]:
    state = world["state"] if left.exists() else "OPEN"
    merged = state == "MERGED"
    answer({"state": state, "isDraft": False, "autoMergeRequest": {}, "headRefOid": "head",
            "mergeStateStatus": "UNKNOWN" if left.exists() else world.get("merge_state", "BLOCKED"),
            "mergedBy": {"login": world["by"]} if merged else None,
            "mergeCommit": {"oid": "merge"} if merged else None})
if args[0] == "api":
    path = next(a for a in args if a.startswith("repos/")).removeprefix("repos/org/repo").removeprefix("/")
    if path == "":
        answer({"allow_auto_merge": world.get("allow", True)})
    if path == "collaborators/author/permission": answer({"permission": "write"})
    if path == "rules/branches/main": answer([])
    if path == "branches/main":
        answer({"commit": {"sha": "merge"}, "protection": {"required_status_checks":
                {"enforcement_level": "everyone", "contexts": ["ci"]}}})
    if path == "actions/runs/1": answer({"workflow_id": 1})
    if path.startswith("actions/runs?head_sha=head&"):
        left.touch()
        run = {"id": 2, "workflow_id": 2, "status": "completed", "conclusion": "success",
               "event": "pull_request", "created_at": "2026-12-26T22:03:00Z", "name": "CI"}
        answer({"workflow_runs": [{**run, **world.get("run", {})}]})
    if path.startswith("actions/runs/2/jobs?"): answer({"jobs": [{"name": "ci", "conclusion": "success"}]})
    if path == "pulls/7/files": answer([{"filename": "package.json"}])
    if path.startswith("contents/.github/workflows?"):
        answer([{"type": "file", "name": n} for n in world["workflows"]])
    if m := re.match(r"contents/\.github/workflows/([^?]+)\?", path):
        answer({"content": base64.b64encode(world["workflows"][m[1]].encode()).decode()})
    if m := re.match(r"actions/workflows/([^/]+)/runs\?head_sha=merge$", path):
        answer({"total_count": log.read_text().split().count(m[1]) if log.exists() else 0})
sys.exit(f"fake gh: unexpected call {args}")
'''


class ReplacedRun(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        slept = f"echo slept >> {self.dir}/slept\n"
        for name, text in {"gh": f"#!{sys.executable}\n{FAKE_GH}", "sleep": f"#!/bin/sh\n{slept}"}.items():
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o755)
        self.output = self.dir / "output"
        self.output.touch()
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE": str(self.dir),
                    "TMPDIR": str(self.dir), "GITHUB_OUTPUT": str(self.output), "GITHUB_RUN_ID": "1",
                    "REPO": "org/repo", "BASE": "main", "PR_URL": "https://example.invalid/7", "PR_NUMBER": "7",
                    "HEAD_SHA": "head", "AUTHOR": "author", "DEPENDABOT": "false", "UPDATE_TYPE": ""}

    def step(self, step):
        done = subprocess.run(["bash", "-c", step["run"]], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("fake gh", done.stderr)
        return done.stdout

    def deploy_step_runs(self):
        """The step's `if:`, which must stay an `||` of `steps.enable.outputs.<name> == 'true'`."""
        outputs = dict(line.split("=", 1) for line in self.output.read_text().splitlines())
        terms = [re.fullmatch(r"steps\.enable\.outputs\.(\w+) == 'true'", t.strip()) for t in DEPLOY["if"].split("||")]
        self.assertTrue(all(terms), DEPLOY["if"])
        return any(outputs.get(t[1]) == "true" for t in terms)

    def run_job(self, state, by=None, workflows=WORKFLOWS, **world):
        (self.dir / "world.json").write_text(json.dumps({"state": state, "by": by, "workflows": workflows, **world}))
        log = self.step(ENABLE)
        if self.deploy_step_runs():
            log += self.step(DEPLOY)
        dispatched = self.dir / "dispatched"
        return (dispatched.read_text().split() if dispatched.exists() else []), log

    def test_merged_by_the_workflow_token_starts_each_due_workflow_once(self):
        dispatched, _ = self.run_job("MERGED", BOT)
        self.assertEqual(dispatched, ["ci.yml", "tag-release.yml"])

    def test_merged_by_a_person_starts_nothing(self):
        dispatched, log = self.run_job("MERGED", "someone")
        self.assertEqual(dispatched, [])
        self.assertIn("Merged by 'someone'", log)

    def test_closed_without_a_merge_starts_nothing(self):
        dispatched, log = self.run_job("CLOSED")
        self.assertEqual(dispatched, [])
        self.assertIn("no longer open and ready (CLOSED", log)

    def test_a_do_not_dispatch_workflow_is_never_started(self):
        marked = {**WORKFLOWS, "deploy-infra.yml": "# auto-merge: do-not-dispatch\n" + PUSH}
        dispatched, log = self.run_job("MERGED", BOT, marked)
        self.assertEqual(dispatched, ["ci.yml", "tag-release.yml"])
        self.assertIn("deploy-infra.yml would have run on this push", log)

    def test_ci_still_running_arms_native_auto_merge_and_ends_without_sleeping(self):
        dispatched, log = self.run_job("OPEN", run={"status": "in_progress", "conclusion": ""})
        self.assertEqual(dispatched, [])
        self.assertIn("Native auto-merge armed", log)
        self.assertIn("--auto --squash --match-head-commit head", (self.dir / "merged_calls").read_text())
        self.assertFalse((self.dir / "slept").exists())

    def test_a_pull_request_mergeable_at_once_is_followed_for_its_deploy_for_a_short_while(self):
        self.run_job("OPEN", merge_state="CLEAN")
        self.assertIn("steps.enable.outputs.merge_state", json.dumps(DEPLOY["env"]))
        self.assertIn("CLEAN|HAS_HOOKS) tries=5", DEPLOY["run"])

    def test_a_run_that_already_failed_arms_nothing(self):
        dispatched, log = self.run_job("OPEN", run={"conclusion": "failure"})
        self.assertEqual(dispatched, [])
        self.assertIn("a check on head did not pass", log)
        self.assertFalse((self.dir / "merged_calls").exists())

    def test_native_auto_merge_switched_off_says_so_and_ends(self):
        for world in ({"allow": False}, {"refuse": "GraphQL: Auto merge is not allowed for this repository"}):
            with self.subTest(world=world):
                _, log = self.run_job("OPEN", **world)
                self.assertIn("native auto-merge is not switched on", log)
                self.assertFalse((self.dir / "slept").exists())

    def test_no_job_may_run_long_or_poll_for_ci(self):
        jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
        for name, job in jobs.items():
            self.assertLessEqual(job["timeout-minutes"], 5, name)
        self.assertNotIn("deadline=", ENABLE["run"])
        self.assertNotIn("seq 1 110", DEPLOY["run"])


if __name__ == "__main__":
    unittest.main()
