"""Runs the auto-merge workflow's own two steps, taken from the file, against a made-up GitHub.

The first case is flowtly-global#1205: auto-merge is on, a push replaces the run, and the pull
request has left the open state when the new run reads the runs on its head. The others are
.github#27: the job reads the runs once, never sleeps for CI, and ends with a message when a run
is unfinished, so that the fleet's auto-merge-rerun.sh runs it again.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/dependabot-auto-merge.yml"
STEPS = {s.get("name"): s for s in yaml.safe_load(WORKFLOW.read_text())["jobs"]["auto-merge"]["steps"]}
ENABLE, DEPLOY = STEPS["Enable auto-merge"], STEPS["Deploy after the merge"]
MARKER = STEPS["Checks still running, will be run again"]

BOT = "github-actions[bot]"
PUSH = "on:\n  push:\n    branches: [main]\n  workflow_dispatch:\n"
WORKFLOWS = {"tag-release.yml": PUSH, "ci.yml": PUSH}

# Stands in for `gh`. The pull request leaves the open state at the first read of the runs on its
# head, which is the wait for CI. An unknown call fails, so a new call in the workflow shows here.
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
    with (root / "merge_calls").open("a") as f:
        f.write(" ".join(args) + "\n")
    sys.exit(0)
sleeps = len((root / "slept").read_text().split()) if (root / "slept").exists() else 0
if args[:2] == ["pr", "view"]:
    if "merge_after" in world:
        state = "MERGED" if sleeps >= world["merge_after"] and (root / "merge_calls").exists() else "OPEN"
    else:
        state = world["state"]
    merged = state == "MERGED"
    answer({"state": state, "isDraft": False, "autoMergeRequest": {} if world.get("armed") else None, "baseRefName": world.get("base", "main"), "headRefOid": "head",
            "mergeStateStatus": world.get("merge_state", "BLOCKED"),
            "mergedBy": {"login": world["by"]} if merged else None,
            "mergeCommit": {"oid": "merge"} if merged else None})
if args[0] == "api":
    path = next(a for a in args if a.startswith("repos/")).removeprefix("repos/org/repo").removeprefix("/")
    if path == "":
        answer({"allow_auto_merge": world.get("allow", True)})
    if path == "collaborators/author/permission": answer({"permission": "write"})
    if path.startswith("rules/branches/"): answer(world.get("rules", []) if path.endswith("/queue") else [])
    if path.startswith("branches/"):
        checks = ["ci"] if path == "branches/main" else []
        answer({"commit": {"sha": "merge"}, "protection": {"required_status_checks":
                {"enforcement_level": "everyone", "contexts": checks}}})
    if path == "actions/runs/1": answer({"workflow_id": 1})
    if path.startswith("actions/runs?head_sha=head&"):
        left.touch()
        ci = {"id": 2, "workflow_id": 2, "status": "completed", "conclusion": "success",
              "event": "pull_request", "created_at": "2026-12-26T22:03:00Z", "name": "CI"}
        answer({"workflow_runs": world["runs"] if "runs" in world else [ci]})
    if re.match(r"actions/runs/\d+/jobs\?", path): answer({"jobs": [{"name": "ci", "conclusion": world.get("job", "success")}]})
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
        outputs = dict(l.split("=", 1) for l in self.output.read_text().splitlines())
        env = {**self.env, "ARMED_STATE": outputs.get("merge_state", ""), "HEAD_SHA": outputs.get("head_sha", "head")}
        done = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True, timeout=60)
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
        outputs = dict(l.split("=", 1) for l in self.output.read_text().splitlines())
        if outputs.get("pending") == "true":
            log += self.step(MARKER)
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

    # .github#27: the job reads the runs once and never waits for CI.
    RUNNING = {"id": 3, "workflow_id": 3, "status": "in_progress", "conclusion": "", "event": "push",
               "created_at": "2026-12-26T22:04:00Z", "name": "Deploy"}
    PASSED = {"id": 2, "workflow_id": 2, "status": "completed", "conclusion": "success", "event": "pull_request",
              "created_at": "2026-12-26T22:03:00Z", "name": "CI"}

    def armed(self):
        path = self.dir / "merge_calls"
        return path.read_text() if path.exists() else ""

    def slept(self):
        return len((self.dir / "slept").read_text().split()) if (self.dir / "slept").exists() else 0

    def test_a_run_still_going_arms_nothing_and_ends_with_the_marker(self):
        _, log = self.run_job("OPEN", runs=[self.PASSED, self.RUNNING])
        self.assertIn("Checks still running on head, will be run again", log)
        self.assertIn("Checks still running, will be run again. Nothing armed.", log)
        self.assertEqual((self.armed(), self.slept()), ("", 0))

    def test_unstable_with_a_run_going_arms_nothing(self):
        _, log = self.run_job("OPEN", merge_state="UNSTABLE", runs=[self.PASSED, self.RUNNING])
        self.assertEqual((self.armed(), self.slept()), ("", 0))
        self.assertIn("will be run again", log)

    def test_a_late_superseded_run_still_counts_as_going(self):
        old = {**self.RUNNING, "id": 4, "created_at": "2026-12-26T21:00:00Z"}
        newer = {**self.RUNNING, "id": 5, "status": "completed", "conclusion": "success"}
        _, log = self.run_job("OPEN", runs=[self.PASSED, old, newer])
        self.assertIn("will be run again", log)
        self.assertEqual(self.armed(), "")

    def test_zero_runs_on_the_head_arms_nothing(self):
        _, log = self.run_job("OPEN", runs=[], merge_state="CLEAN")
        self.assertIn("no workflow ran on head", log)
        self.assertEqual(self.armed(), "")

    def test_a_red_run_arms_nothing_and_says_so(self):
        _, log = self.run_job("OPEN", runs=[{**self.PASSED, "conclusion": "failure"}])
        self.assertIn("a check on head did not pass", log)
        self.assertEqual(self.armed(), "")

    def test_a_pull_request_merged_while_a_run_is_going_still_gets_its_deploy(self):
        dispatched, log = self.run_job("MERGED", BOT, runs=[self.PASSED, self.RUNNING])
        self.assertEqual(dispatched, ["ci.yml", "tag-release.yml"])
        self.assertNotIn("will be run again", log)

    def test_a_pull_request_retargeted_to_an_unprotected_base_is_not_armed(self):
        _, log = self.run_job("OPEN", base="elsewhere")
        self.assertIn("'elsewhere' has no required status check", log)
        self.assertEqual(self.armed(), "")

    def test_an_armed_pull_request_is_disarmed_when_the_new_head_is_not_green(self):
        for world in ({"runs": [self.PASSED, self.RUNNING]}, {"runs": [{**self.PASSED, "conclusion": "failure"}]},
                      {"runs": []}):
            with self.subTest(world=world):
                (self.dir / "merge_calls").unlink(missing_ok=True)
                self.run_job("OPEN", armed=True, **world)
                self.assertEqual(self.armed(), "pr merge --disable-auto https://example.invalid/7\n")

    def test_a_pull_request_that_is_not_armed_is_not_disarmed(self):
        self.run_job("OPEN", runs=[self.PASSED, self.RUNNING])
        self.assertEqual(self.armed(), "")

    def test_a_run_held_for_hours_is_called_out(self):
        held = {**self.RUNNING, "status": "waiting", "created_at": "2020-01-01T00:00:00Z"}
        _, log = self.run_job("OPEN", runs=[self.PASSED, held])
        self.assertIn("Run 'Deploy' on head has been waiting since 2020-01-01T00:00:00Z", log)

    def test_a_run_started_a_moment_ago_is_not_called_out(self):
        fresh = {**self.RUNNING, "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        _, log = self.run_job("OPEN", runs=[self.PASSED, fresh])
        self.assertNotIn("has been", log)

    def test_a_red_job_in_a_green_run_arms_nothing(self):
        _, log = self.run_job("OPEN", job="failure")
        self.assertIn("did not pass: ci (failure)", log)
        self.assertEqual(self.armed(), "")

    def test_all_finished_and_green_arms_pinned_and_a_blocked_pull_request_is_not_waited_for(self):
        _, log = self.run_job("OPEN", merge_state="BLOCKED", merge_after=99)
        self.assertIn("--auto --squash --match-head-commit head", self.armed())
        self.assertEqual(self.slept(), 0)
        self.assertIn("Not merged yet", log)

    def test_a_clean_pull_request_is_followed_through_the_merge_and_its_deploy_dispatched(self):
        dispatched, log = self.run_job("OPEN", merge_state="CLEAN", merge_after=2, by=BOT)
        self.assertEqual(self.slept(), 2)
        self.assertEqual(dispatched, ["ci.yml", "tag-release.yml"])

    def test_a_clean_pull_request_that_never_merges_gives_up_after_three_looks(self):
        _, log = self.run_job("OPEN", merge_state="CLEAN", merge_after=99)
        self.assertEqual(self.slept(), 2)
        self.assertIn("Not merged yet", log)

    def test_native_auto_merge_switched_off_says_so_and_ends(self):
        for world in ({"allow": False}, {"refuse": "GraphQL: Auto merge is not allowed for this repository"}):
            with self.subTest(world=world):
                _, log = self.run_job("OPEN", **world)
                self.assertIn("native auto-merge is not switched on", log)
                self.assertEqual(self.slept(), 0)

    def test_every_job_and_the_long_steps_are_bounded(self):
        for name, job in yaml.safe_load(WORKFLOW.read_text())["jobs"].items():
            self.assertLessEqual(job["timeout-minutes"], 5, name)
        job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["auto-merge"]
        steps = sum(st.get("timeout-minutes", 0) for st in job["steps"])
        self.assertLess(steps, job["timeout-minutes"])
        # The deploy step must keep most of its own budget for the dispatch after the merge look.
        tries = int(re.search(r"tries=(\d+);", DEPLOY["run"])[1])
        nap = int(re.search(r"sleep (\d+)", DEPLOY["run"])[1])
        self.assertLessEqual((tries - 1) * nap, DEPLOY["timeout-minutes"] * 60 * 0.25)

    def test_the_marker_step_name_is_the_one_the_fleet_reads(self):
        self.assertEqual(MARKER["name"], "Checks still running, will be run again")


if __name__ == "__main__":
    unittest.main()
