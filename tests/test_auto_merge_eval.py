"""The push-rule evaluator of the auto-merge workflow, taken from the file, on made-up workflows.

It decides which workflows are dispatched after a merge by GITHUB_TOKEN, so a wrong answer is a
skipped or a doubled deploy. These cases pin what it answers today. Also: every shell step of the
workflows here parses.
"""
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
STEPS = yaml.safe_load((WORKFLOWS / "dependabot-auto-merge.yml").read_text())["jobs"]["auto-merge"]["steps"]
DEPLOY = next(s for s in STEPS if s.get("name") == "Deploy after the merge")
EVAL = re.search(r"^cat > \"\$work/eval\.py\" <<'PY'\n(.*?)^PY$", DEPLOY["run"], re.M | re.S)[1]


def push(body=""):
    """A workflow with this `push:` block, which can also be dispatched."""
    return "on:\n  push:\n" + textwrap.indent(textwrap.dedent(body), "    ") + "  workflow_dispatch:\n"


class Evaluator(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / "eval.py").write_text(EVAL)

    def verdict(self, workflow, changed=("src/app.js",), branch="main"):
        (self.dir / "wf.yml").write_text(workflow)
        (self.dir / "changed").write_text("\n".join(changed) + "\n")
        done = subprocess.run([sys.executable, "eval.py", branch, "wf.yml", "changed"],
                              cwd=self.dir, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return tuple(done.stdout.splitlines())

    def check(self, cases):
        for name, (args, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.verdict(*args), expected)

    YES = ("TRIGGERS", "DISPATCHABLE")
    NO = ("IGNORED", "DISPATCHABLE")

    def test_which_events_count(self):
        self.check({
            "push as a string": (["on: push\n"], ("TRIGGERS", "NOT_DISPATCHABLE")),
            "a list": (["on: [push, workflow_dispatch]\n"], self.YES),
            "push with nothing under it": ([push()], self.YES),
            "no push": (["on: pull_request\n"], ("IGNORED", "NOT_DISPATCHABLE")),
            "dispatch only": (["on:\n  workflow_dispatch:\n"], ("IGNORED", "NOT_DISPATCHABLE")),
            "no dispatch": (["on:\n  push:\n    branches: [main]\n"], ("TRIGGERS", "NOT_DISPATCHABLE")),
        })

    def test_branches(self):
        self.check({
            "named": ([push("branches: [main]\n")], self.YES),
            "another": ([push("branches: [preprod]\n")], self.NO),
            "star stops at a slash": ([push("branches: ['rel*']\n"), ["a"], "release/1"], self.NO),
            "double star crosses it": ([push("branches: ['release/**']\n"), ["a"], "release/1/2"], self.YES),
            "negated pattern": ([push("branches: ['!main']\n")], ("UNKNOWN branch pattern", "DISPATCHABLE")),
            "branches-ignore": ([push("branches-ignore: [x]\n")], ("UNKNOWN branch filter", "DISPATCHABLE")),
            "tags only": ([push("tags: ['v*']\n")], ("UNKNOWN branch filter", "DISPATCHABLE")),
            "tags and branches": ([push("tags: ['v*']\nbranches: [main]\n")], self.YES),
        })

    def test_paths(self):
        self.check({
            "hit": ([push("paths: ['src/**']\n"), ["README.md", "src/a/b.js"]], self.YES),
            "miss": ([push("paths: ['src/**']\n"), ["README.md"]], self.NO),
            "star stays in one folder": ([push("paths: ['src/*']\n"), ["src/a/b.js"]], self.NO),
            "leading double star matches the root": ([push("paths: ['**/x.tf']\n"), ["x.tf"]], self.YES),
            "a dot is a dot": ([push("paths: ['a.js']\n"), ["abjs"]], self.NO),
            "negated pattern": ([push("paths: ['!docs/**']\n")], ("UNKNOWN paths pattern", "DISPATCHABLE")),
            "a plain hit before the unsupported one": ([push("paths: ['src/**', '!docs/**']\n")], self.YES),
            "all ignored": ([push("paths-ignore: ['docs/**', '*.md']\n"), ["docs/a", "README.md"]], self.NO),
            "one not ignored": ([push("paths-ignore: ['docs/**']\n"), ["docs/a", "src/b"]], self.YES),
            "unsupported ignore": ([push("paths-ignore: ['[ab]']\n")], ("UNKNOWN paths-ignore pattern", "DISPATCHABLE")),
            "another branch wins over paths": ([push("branches: [preprod]\npaths: ['src/**']\n")], self.NO),
        })

    def test_a_question_mark_is_zero_or_one_of_the_character_before_it(self):
        jsx = push("paths: ['web/*.jsx?']\n")
        unknown = ("UNKNOWN paths pattern", "DISPATCHABLE")
        self.check({
            "without the character": ([jsx, ["web/page.js"]], self.YES),
            "with it": ([jsx, ["web/page.jsx"]], self.YES),
            "another character": ([jsx, ["web/page.jsy"]], self.NO),
            "two of them": ([jsx, ["web/page.jsxx"]], self.NO),
            "a branch": ([push("branches: ['mains?']\n")], self.YES),
            "after a star": ([push("paths: ['web/*?']\n"), ["web/a"]], unknown),
            "after a double star": ([push("paths: ['**/?a']\n"), ["a"]], unknown),
            "nothing before it": ([push("paths: ['?a']\n"), ["a"]], unknown),
            "after a backslash": ([push("paths: ['a\\\\?']\n"), ["a"]], unknown),
            "twice": ([push("paths: ['ab??']\n"), ["a"]], unknown),
            "a path with none is read as before": ([push("paths: ['web/page.js']\n"), ["web/page.js"]], self.YES),
            "and stays literal": ([push("paths: ['web/page.js']\n"), ["web/page.j"]], self.NO),
        })

    def test_opting_out_of_the_dispatch(self):
        mark = "  # auto-merge: do-not-dispatch (a dispatch applies)\n"
        self.check({
            "due": ([mark + push()], ("TRIGGERS", "NOT_DISPATCHABLE opted out")),
            "not due": ([mark + push("paths: ['infra/**']\n")], self.NO),
            "no dispatch to refuse": ([mark + "on: push\n"], ("TRIGGERS", "NOT_DISPATCHABLE")),
        })

    def test_a_file_it_cannot_read_is_unknown(self):
        self.check({
            "broken yaml": (["on: [push\n"], ("UNKNOWN unparseable", "NOT_DISPATCHABLE")),
            "a list": (["- push\n"], ("UNKNOWN not a mapping", "NOT_DISPATCHABLE")),
        })


class ShellSteps(unittest.TestCase):
    def test_every_run_step_parses(self):
        seen = 0
        for path in sorted(WORKFLOWS.glob("*.y*ml")):
            for job in yaml.safe_load(path.read_text())["jobs"].values():
                for step in job.get("steps", []):
                    if "run" not in step or step.get("shell", "bash") != "bash":
                        continue
                    seen += 1
                    with self.subTest(file=path.name, step=step.get("name")):
                        done = subprocess.run(["bash", "-n"], input=step["run"], capture_output=True, text=True)
                        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertGreater(seen, 0)


if __name__ == "__main__":
    unittest.main()
