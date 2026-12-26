"""Runs actions/pr-title and actions/pr-body-gate against a local stand-in for GitHub's API."""
import json
import os
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ACTIONS = Path(__file__).resolve().parents[1] / "actions"
ESCAPE = "Escape: no test exercised the empty list, so the crash shipped unseen."
CASE = "Reporter case: a guest account that opens an empty album with a shared link."
WAIVER = "No regression test: the fault only shows against the live third party system."
TEST_FILE = ["tests/test_list.py"]


class Api(BaseHTTPRequestHandler):
    """One pull request, listed in pages the way GitHub lists it."""

    def do_GET(self):
        url, pr = urlparse(self.path), self.server.pr
        lists = {"/files": [{"filename": f} for f in pr["files"]],
                 "/commits": [{"commit": {"message": m}} for m in pr["commits"]]}
        root = "/repos/some/repo/pulls/7"
        if self.headers["Authorization"] != "Bearer token" or not url.path.startswith(root):
            return self.send_error(404)
        if url.path == root:
            answer = {"title": pr["title"], "body": pr["body"], "changed_files": len(pr["files"]),
                      "commits": pr.get("commit_count", len(pr["commits"]))}
        else:
            query = {k: int(v[0]) for k, v in parse_qs(url.query).items()}
            end = query["page"] * query["per_page"]
            answer = lists[url.path[len(root):]][end - query["per_page"]:end]
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data) + pr.get("missing_bytes", 0)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class PullRequest(unittest.TestCase):
    def setUp(self):
        self.api = HTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=self.api.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)

    def run_action(self, title="feat: x", body="", files=(), commits=("feat: x",), env=None, **pr):
        self.api.pr = {"title": title, "body": body, "files": list(files), "commits": list(commits), **pr}
        run = subprocess.run(
            [sys.executable, str(ACTIONS / self.script)], capture_output=True, text=True,
            env={**os.environ, "GITHUB_API_URL": f"http://127.0.0.1:{self.api.server_port}",
                 "GITHUB_REPOSITORY": "some/repo", "PR_NUMBER": "7", "GH_TOKEN": "token",
                 "EXTRA_FIELDS": "", **(env or {})})
        self.assertEqual(run.stderr, "")
        return run.returncode, run.stdout

    def assertGreen(self, **pr):
        self.assertEqual(self.run_action(**pr)[0], 0, pr)

    def assertRed(self, *said, **pr):
        """Red, with exactly one annotation for each expected text, in order."""
        code, out = self.run_action(**pr)
        self.assertEqual(code, 1, pr)
        annotations = [line for line in out.splitlines() if line.startswith("::error::")]
        self.assertEqual(len(annotations), len(said), out)
        for text, annotation in zip(said, annotations):
            self.assertIn(text, annotation)


class CannotLook:
    """Both actions: red with one plain sentence when the pull request cannot be read."""

    def test_no_pull_request_is_red(self):
        self.assertRed("pull_request events", env={"PR_NUMBER": ""})

    def test_unreadable_pull_request_is_red(self):
        self.assertRed("could not be read", env={"GH_TOKEN": "wrong"})
        self.assertRed("could not be read", env={"GITHUB_API_URL": "http://127.0.0.1:1"})
        self.assertRed("could not be read", missing_bytes=9)

    def test_list_that_github_cuts_short_is_red(self):
        self.assertRed("1 of 300", commit_count=300)


class Title(CannotLook, PullRequest):
    script = "pr-title/check.py"

    def test_conventional_titles_are_green(self):
        for kind in ("feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci",
                     "chore", "revert"):
            self.assertGreen(title=f"{kind}: add a thing")
        self.assertGreen(title="feat(lead-forms)!: drop the old endpoint")

    def test_other_titles_are_red(self):
        for title in ("Add a thing", "bump: v2.3.0", "wip: x", "Feat: x", "feat x", "feat:x", "feat: ",
                      "feat(): x", "feature: x", ""):
            with self.subTest(title):
                self.assertRed("Conventional Commits", title=title)

    def test_ai_author_in_any_commit_is_red(self):
        for line in ("Co-Authored-By: Claude <noreply@anthropic.com>",
                     "co-authored-by: Copilot <copilot@example.com>", "Claude-Session: 1",
                     "  Co-authored-by: Copilot <copilot@example.com>",
                     "\U0001F916 Generated with [Claude Code](https://example.com)"):
            with self.subTest(line):
                commits = ["fix: y"] * 120 + [f"feat: x\n\nWhy.\n\n{line}"]
                self.assertRed("AI author", commits=commits)

    def test_human_trailers_and_prose_are_green(self):
        self.assertGreen(commits=["feat: x\n\nRefuse a line such as Co-Authored-By: Claude.\n\n"
                                  "Co-authored-by: Ada Geminiani <ada@example.com>\n"
                                  "Signed-off-by: Ada Example <ada@example.com>"])

    def test_title_and_commit_are_reported_at_once(self):
        self.assertRed("Conventional Commits", "AI author", title="x",
                       commits=["x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"])


class BodyGate(CannotLook, PullRequest):
    script = "pr-body-gate/gate.py"

    def test_only_a_fix_is_gated(self):
        for title in ("feat(x): y", "docs: z", "revert: fix(auth): x", "Fix the thing"):
            self.assertGreen(title=title)

    def test_fix_without_record_is_red(self):
        for title in ("fix: x", "fix(auth)!: x"):
            self.assertRed("`Escape:`", "changes no test file", title=title, body=None)

    def test_fix_named_only_by_a_commit_is_gated(self):
        commits = ["chore: y"] * 120 + ["fix(x): repair\n\nbody"]
        self.assertRed("`Escape:`", title="Prose", commits=commits, files=TEST_FILE)
        self.assertGreen(title="Prose", commits=["chore: y\n\nfix: not a subject"])

    def test_complete_fix_is_green(self):
        self.assertGreen(title="fix: x", body=ESCAPE, files=["a.py"] * 120 + TEST_FILE)
        self.assertGreen(title="fix: x", body=f"{ESCAPE}\n\n{WAIVER}", files=["a.py"])

    def test_empty_or_placeholder_field_is_red(self):
        for value in ("", "n/a", "TBD", "<why>"):
            with self.subTest(value):
                self.assertRed("`Escape:`", title="fix: x", body=f"Escape: {value}", files=TEST_FILE)
                self.assertRed("`No regression test:`", title="fix: x",
                               body=f"{ESCAPE}\n\nNo regression test: {value}")

    def test_field_spellings(self):
        value = ESCAPE[len("Escape: "):]
        for line in ("**Escape:** {}", "**Escape**: {}", "## Escape: {}", "escape: {}",
                     "- **Escape:** {}", "  - Escape: {}", "Escape: no test\nexercised {}"):
            with self.subTest(line):
                self.assertGreen(title="fix: x", body="Intro.\n\n" + line.format(value), files=TEST_FILE)
        self.assertGreen(title="fix: x", body=f"Intro.\r\n{ESCAPE}\r\n", files=TEST_FILE)

    def test_where_a_field_ends(self):
        rest = "ran the whole suite, all of it passed, plus a red run first"
        for body in (f"Escape: short\nValidation: {rest}", f"- **Escape:** short\n- **Validation:** {rest}",
                     f"Escape: short\n\n{rest}", f"Escape: short\r\n\r\n{rest}"):
            with self.subTest(body):
                self.assertRed("`Escape:`", title="fix: x", body=body, files=TEST_FILE)
        self.assertGreen(title="fix: x", body="Escape: it shipped:\n- root cause: null came back\n"
                         "- unit tests: none covered it", files=TEST_FILE)

    def test_what_counts_as_a_test_file(self):
        for path in ("tests/Foo/Bar.php", "src/FooTest.php", "test_x.py", "pkg/x_test.go", "src/a.test.ts",
                     "src/a.spec.jsx", "scripts/a.test.mjs", "src/__tests__/a.tsx", "spec/a.rb"):
            with self.subTest(path):
                self.assertGreen(title="fix: x", body=ESCAPE, files=[path])
        for path in ("src/latest.py", "docs/testing.md", "src/contest.ts"):
            with self.subTest(path):
                self.assertRed("changes no test file", title="fix: x", body=ESCAPE, files=[path])

    def test_extra_field_is_asked_of_a_fix_only(self):
        env = {"EXTRA_FIELDS": "Reporter case\n"}
        self.assertGreen(env=env)
        self.assertRed("`Reporter case:`", title="fix: x", body=f"{ESCAPE}\n\n{WAIVER}", env=env)
        self.assertRed("`Reporter case:`", title="fix: x", body=f"{ESCAPE}\nReporter case: n/a",
                       files=TEST_FILE, env=env)
        self.assertGreen(title="fix: x", body=f"{ESCAPE}\n\n{CASE}", files=TEST_FILE, env=env)


if __name__ == "__main__":
    unittest.main()
