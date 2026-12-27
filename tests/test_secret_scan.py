"""Runs actions/secret-scan/scan.sh against small repositories built here, with the real scanner."""
import contextlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCAN = Path(__file__).resolve().parents[1] / "actions/secret-scan/scan.sh"
# Shaped like a token and never one: put together here so that the tree holds no match.
FAKE = "gh" + "p_" + "zyxwvutsrqponmlkjihgfedcba" + "0123456789"
SECRET_LINE = "app.txt:github-pat:1"
NAME_LINE = "conf/x-key.json:credential-file-name:1"
ALLOW_ALL = "[extend]\nuseDefault = true\n[[allowlists]]\npaths = ['''app\\.txt''']\n"

HOME = tempfile.mkdtemp()  # shared, so the scanner is downloaded once
unittest.addModuleCleanup(shutil.rmtree, HOME)


class SecretScan(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.repo = self.dir / "repo"
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.dir)
        self.base = self.commit({"readme.txt": "hello\n"})

    def git(self, *args, cwd=None):
        who = {f"GIT_{r}_{k}": v for r in ("AUTHOR", "COMMITTER")
               for k, v in (("NAME", "test"), ("EMAIL", "test@example.com"))}
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env={**os.environ, **who},
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files, remove=()):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        for name in remove:
            (self.repo / name).unlink()
        self.git("add", "--all", "--force")
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def scan(self, base=None, head="HEAD", cwd=None, **env):
        run = subprocess.run([str(SCAN)], cwd=cwd or self.repo, capture_output=True, encoding="utf-8", errors="replace",
                             env={**os.environ, "HOME": HOME, "BASE_COMMIT": self.base if base is None else base,
                                  "HEAD_COMMIT": head, **env})
        self.output = run.stdout + run.stderr
        self.assertNotIn(FAKE, self.output)
        return run.returncode

    def assertGreen(self, **kw):
        self.assertEqual(self.scan(**kw), 0, self.output)

    def assertRed(self, *said, **kw):
        self.assertEqual(self.scan(**kw), 1, self.output)
        for text in said:
            self.assertIn(text, self.output)

    def assertRefused(self, *lines, **kw):
        self.assertRed("::error::This change adds a secret or a credential file name", *lines, **kw)

    # What it refuses

    def test_clean_change_is_green(self):
        self.commit({"app.txt": "hello\n"})
        self.assertGreen()

    def test_planted_secret_is_red(self):
        self.commit({"app.txt": f"token = {FAKE}\n"})
        self.assertRefused(SECRET_LINE)

    def test_secret_removed_by_a_later_commit_is_red(self):
        self.commit({"app.txt": f"token = {FAKE}\n"})
        self.commit({}, remove=["app.txt"])
        self.assertRefused(SECRET_LINE)

    def test_secret_and_name_added_only_by_a_merge_commit_are_red(self):
        self.git("checkout", "-q", "-b", "topic")
        self.commit({"topic.txt": "t\n"})
        self.git("checkout", "-q", "main")
        self.base = self.commit({"main.txt": "m\n"})
        self.git("checkout", "-q", "topic")
        self.git("merge", "-q", "--no-commit", "main")
        self.commit({"app.txt": f"token = {FAKE}\n", "conf/x-key.json": "{}\n"})
        self.assertRefused(SECRET_LINE, NAME_LINE)

    def test_merge_that_brings_an_old_secret_from_the_base_is_green(self):
        lines = "".join(f"line {n}\n" for n in range(20))
        self.commit({"both.txt": lines})
        self.git("checkout", "-q", "-b", "topic")
        self.commit({"both.txt": lines + "topic\n"})
        self.git("checkout", "-q", "main")
        self.base = self.commit({"app.txt": f"token = {FAKE}\n", "both.txt": f"token = {FAKE}\n{lines}"})
        self.git("checkout", "-q", "topic")
        self.git("merge", "-q", "--no-edit", "main")
        self.assertGreen()

    def test_change_cannot_hide_a_file_from_the_diff(self):
        self.commit({".gitattributes": "*.txt -diff\n", "app.txt": f"token = {FAKE}\n"})
        self.assertRefused(SECRET_LINE)

    def test_file_that_git_takes_for_binary_is_scanned(self):
        self.commit({"app.txt": f"token = {FAKE}\n\0"})
        self.assertRefused(SECRET_LINE)

    def test_secret_moved_out_of_a_skipped_path_is_red(self):
        self.commit({"yarn.lock": f"token = {FAKE}\n"})  # gitleaks skips lock files
        self.git("mv", "yarn.lock", "app.txt")
        self.commit({})
        self.assertRefused(SECRET_LINE)

    def test_secret_that_a_merge_moves_out_of_a_skipped_path_is_red(self):
        lines = "".join(f"line {n}\n" for n in range(20))
        self.base = self.commit({"yarn.lock": lines})
        self.git("checkout", "-q", "-b", "topic")
        self.commit({"yarn.lock": f"token = {FAKE}\n{lines}"})
        self.git("checkout", "-q", "main")
        self.git("mv", "yarn.lock", "app.txt")
        renamed = self.commit({})
        with self.subTest("the rename is on the base, not merged yet"):
            self.assertRefused(SECRET_LINE + "  in the merged result", base=renamed, head="topic")
        self.git("checkout", "-q", "topic")
        self.git("merge", "-q", "--no-edit", "main")
        with self.subTest("the merge is part of the change"):
            self.assertRefused(SECRET_LINE + "  in the merged result")

    def test_secret_put_together_by_two_commits_is_red(self):
        begin, end = ("-----{} RSA PRIVATE".format(word) + " KEY-----\n" for word in ("BEGIN", "END"))
        self.commit({"app.txt": begin + end})
        self.assertGreen()
        self.commit({"app.txt": begin + "Zm9vYmFy" * 12 + "\n" + end})
        self.assertRefused("app.txt:private-key:1  in the merged result")

    def test_key_filled_in_between_lines_that_were_there_is_red(self):
        begin, end = ("-----{} RSA PRIVATE".format(word) + " KEY-----\n" for word in ("BEGIN", "END"))
        old = f"token = {FAKE}\n"
        self.base = self.commit({"żółć.txt": old + begin + "REPLACE_ME\n" + end})
        self.commit({"żółć.txt": "moved\n" + old + begin + "REPLACE_ME\n" + end})
        self.assertGreen()
        filled = self.commit({"żółć.txt": old + begin + "Zm9vYmFy" * 12 + "\n" + end})
        self.commit({}, remove=["żółć.txt"])
        self.assertRefused(f"żółć.txt:private-key:2  in {filled}")
        self.assertNotIn("github-pat", self.output)

    def test_key_put_in_place_of_another_is_red(self):
        begin, end = ("-----{} RSA PRIVATE".format(word) + " KEY-----\n" for word in ("BEGIN", "END"))
        self.base = self.commit({"app.txt": begin + "ZHVtbXkh" * 12 + "\n" + end})
        self.commit({"app.txt": begin + "Zm9vYmFy" * 12 + "\n" + end})
        self.assertRefused("app.txt:private-key:1")

    def test_key_that_only_a_merge_completes_is_red(self):
        begin, end = ("-----{} RSA PRIVATE".format(word) + " KEY-----\n" for word in ("BEGIN", "END"))
        body = "Zm9vYmFy" * 12
        self.commit({"app.txt": f"{begin}REPLACE_ME\n{end}", "sides.txt": "1\n2\n3\nREPLACE_ME\n4\n5\n6\n"})
        self.git("checkout", "-q", "-b", "topic")
        self.commit({"topic.txt": "t\n"})
        self.git("checkout", "-q", "main")
        self.base = self.commit({"main.txt": "m\n"})
        self.git("checkout", "-q", "topic")
        self.git("merge", "-q", "--no-commit", "main")
        merge = self.commit({"app.txt": f"{begin}{body}\n{end}"})
        self.commit({}, remove=["app.txt"])
        with self.subTest("in the merge commit, gone after it"):
            self.assertRefused(f"app.txt:private-key:1  in {merge}")
        with self.subTest("half on each side"):
            self.git("checkout", "-q", "-b", "body", self.base)
            self.commit({"sides.txt": f"1\n2\n3\n{body}\n4\n5\n6\n"})
            self.git("checkout", "-q", "main")
            markers = self.commit({"sides.txt": f"{begin}1\n2\n3\nREPLACE_ME\n4\n5\n6\n{end}"})
            self.assertRefused("sides.txt:private-key:1  in the merged result", base=markers, head="body")

    def test_git_settings_of_the_runner_hide_nothing(self):
        config = self.dir / "gitconfig"
        config.write_text("[color]\n\tui = always\n")
        template = self.dir / "template"
        template.mkdir()
        shutil.copy(config, template / "config")
        self.commit({"app.txt": f"token = {FAKE}\n"})
        for env in ({"GIT_CONFIG_GLOBAL": str(config)}, {"GIT_CONFIG_SYSTEM": str(config)},
                    {"GIT_TEMPLATE_DIR": str(template)},
                    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "color.ui", "GIT_CONFIG_VALUE_0": "always"}):
            with self.subTest(env):
                self.assertRefused(SECRET_LINE, **env)

    def test_change_that_conflicts_with_the_base_is_scanned(self):
        self.git("checkout", "-q", "-b", "topic")
        self.commit({"readme.txt": "topic\n"})
        self.git("checkout", "-q", "main")
        conflicting = self.commit({"readme.txt": "main\n"})
        self.assertGreen(base=conflicting, head="topic")
        self.git("checkout", "-q", "topic")
        self.commit({"app.txt": f"token = {FAKE}\n"})
        self.assertRefused(SECRET_LINE, base=conflicting, head="topic")

    def test_inline_allow_comment_does_not_exempt(self):
        self.commit({"app.txt": f"token = {FAKE} # gitleaks:allow\n"})
        self.assertRefused(SECRET_LINE)

    def test_credential_file_names_are_red(self):
        names = [".env", "app/.env.production", "infra/prod.tfvars", "conf/x-key.json",
                 "gcp-credentials-prod.json", "android/keystore.properties", "home/.gcloud/config",
                 "conf/żółć-key.json"]
        self.commit({name: "{}\n" for name in names})
        self.assertRefused(*[f"{name}:credential-file-name:1" for name in names])

    def test_credential_file_name_that_is_not_utf_8_is_red(self):
        with open(os.fsencode(self.repo) + b"/\xb3-key.json", "w") as file:
            file.write("{}\n")
        self.commit({})
        self.assertRefused("-key.json:credential-file-name:1", LC_ALL="C.UTF-8")

    def test_placeholder_file_names_are_green(self):
        self.commit({name: "KEY=\n" for name in [
            ".env.example", "app/.env.dist", "prod.tfvars.sample", "x-key.json.template"]})
        self.assertGreen()

    def test_file_name_cannot_start_a_line_in_the_log(self):
        self.commit({"a\r::warning::b\n::warning::c.txt": f"token = {FAKE}\n"})
        self.assertRefused("a?::warning::b?::warning::c.txt:github-pat:1")

    def test_editing_a_tracked_credential_file_name_is_green(self):
        self.base = self.commit({"conf/x-key.json": "{}\n"})
        self.commit({"conf/x-key.json": "{ }\n"})
        self.assertGreen()

    # Exemptions

    EXEMPTIONS = {
        "list": (SECRET_LINE, {"app.txt": f"token = {FAKE}\n"}, {".gitleaksignore": SECRET_LINE + " \r\n"}),
        "config": (SECRET_LINE, {"app.txt": f"token = {FAKE}\n"}, {".gitleaks.toml": ALLOW_ALL}),
        "name": (NAME_LINE, {"conf/x-key.json": "{}\n"},
                 {".gitleaksignore": f"# test key\n\n{NAME_LINE}\n"}),
    }

    def test_exemption_added_by_the_change_is_red(self):
        for name, (line, files, exemption) in self.EXEMPTIONS.items():
            with self.subTest(name):
                self.git("checkout", "-q", "-B", "topic", self.base)
                self.commit({**files, **exemption})
                self.assertRefused(line)

    def test_exemption_on_the_base_is_green(self):
        start = self.base
        for name, (_, files, exemption) in self.EXEMPTIONS.items():
            with self.subTest(name):
                self.git("checkout", "-q", "-B", "topic", start)
                self.base = self.commit(exemption)
                self.commit(files)
                self.assertGreen()

    def test_exemption_in_a_commit_that_replaces_the_base_is_red(self):
        self.git("checkout", "-q", "-b", "allows")
        allows = self.commit({".gitleaks.toml": ALLOW_ALL})
        self.git("checkout", "-q", "main")
        self.commit({"app.txt": f"token = {FAKE}\n"})
        self.git("replace", self.base, allows)
        self.assertIn("allowlists", self.git("show", f"{self.base}:.gitleaks.toml"))
        self.assertRefused(SECRET_LINE)

    # Red when it could not look

    def test_missing_base_is_red(self):
        self.commit({"app.txt": "hello\n"})
        for base in ("", "0" * 40):
            with self.subTest(base):
                self.assertRed("::error::The base commit is not in this clone", base=base)

    def test_missing_head_is_red(self):
        self.assertRed("::error::The head commit is not in this clone", head="0" * 40)

    def test_range_without_commits_is_red(self):
        self.assertRed("::error::There is no commit between base and head", head=self.base)

    NOT_FULL = "::error::This is not a full clone"

    def test_shallow_clone_is_red(self):
        self.commit({"app.txt": "hello\n"})
        self.git("clone", "-q", "--depth=1", f"file://{self.repo}", str(self.dir / "shallow"))
        for base in ("HEAD", self.base):
            with self.subTest(base):
                self.assertRed(self.NOT_FULL, cwd=self.dir / "shallow", base=base)

    def test_history_cut_between_base_and_head_is_red(self):
        self.commit({"app.txt": f"token = {FAKE}\n"})
        self.commit({}, remove=["app.txt"])
        clone = self.dir / "cut"
        self.git("clone", "-q", "--depth=1", f"file://{self.repo}", str(clone))
        self.git("fetch", "-q", "--depth=1", "origin", f"{self.base}:refs/heads/base", cwd=clone)
        self.assertEqual(self.git("rev-list", "--count", f"{self.base}..HEAD", cwd=clone), "1")  # of two
        self.assertRed(self.NOT_FULL, cwd=clone)

    def test_shallow_mark_anywhere_in_the_history_is_red(self):
        old = self.base
        self.git("checkout", "-q", "-b", "side")
        side = self.commit({"side.txt": "s\n"})
        self.git("checkout", "-q", "main")
        self.base = self.commit({"main.txt": "m\n"})
        self.git("checkout", "-q", "-b", "topic", old)
        first = self.commit({"topic.txt": "t\n"})
        self.git("merge", "-q", "--no-edit", "side")
        self.assertGreen()
        for name, marked in {"head": "HEAD", "first": first, "side": side, "base": self.base, "old": old}.items():
            with self.subTest(name):
                (self.repo / ".git/shallow").write_text(self.git("rev-parse", marked) + "\n")
                self.assertRed(self.NOT_FULL)

    def test_shallow_mark_left_by_an_earlier_job_does_not_count(self):
        # A job fetched only the merge commit of another pull request. Once the server has dropped that
        # commit, it cannot say that its history is there, and --unshallow leaves the mark.
        self.git("checkout", "-q", "--detach")
        self.commit({"other.txt": "o\n"})
        self.git("update-ref", "refs/pull/1/merge", "HEAD")
        kept = self.dir / "kept"
        self.git("init", "-q", str(kept))
        fetch = ("fetch", "-q", "--no-tags", "--prune")
        self.git(*fetch, "--depth=1", f"file://{self.repo}", "+refs/pull/1/merge:refs/remotes/pull/1/merge", cwd=kept)
        self.git("checkout", "-q", "main")
        self.git("update-ref", "-d", "refs/pull/1/merge")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.git("prune", "--expire=now")
        self.commit({"app.txt": "hello\n"})
        clean = self.git("rev-parse", "HEAD")
        secret = self.commit({"app.txt": f"token = {FAKE}\n"})
        self.git(*fetch, "--unshallow", f"file://{self.repo}", "+refs/heads/*:refs/remotes/origin/*", cwd=kept)
        self.assertEqual(self.git("rev-parse", "--is-shallow-repository", cwd=kept), "true")
        self.assertGreen(cwd=kept, head=clean)
        self.assertRefused(SECRET_LINE, cwd=kept, head=secret)
        for name, commits in {"base": {"base": "0" * 40}, "head": {"head": "0" * 40}}.items():
            with self.subTest(f"{name} is missing"):
                self.assertRed(self.NOT_FULL, cwd=kept, **{"head": clean, **commits})

    def test_shallow_marks_named_by_the_environment_hide_nothing(self):
        self.git("checkout", "-q", "-b", "side")
        self.commit({"app.txt": f"token = {FAKE}\n"})
        side = self.commit({}, remove=["app.txt"])
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-edit", "side")
        (self.repo / ".git/shallow").write_text("1" * 40 + "\n")
        marks = self.dir / "marks"
        marks.write_text(side + "\n")
        self.assertRefused(SECRET_LINE, GIT_SHALLOW_FILE=str(marks))

    def test_merge_of_more_than_two_parents_is_red(self):
        sides = []
        for side in ("one", "two"):
            self.git("checkout", "-q", "-b", side, self.base)
            sides.append(self.commit({f"{side}.txt": "hello\n"}))
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "octopus", *sides)
        self.assertEqual(len(self.git("log", "-1", "--format=%P").split()), 3)
        self.assertRed("::error::A merge commit with more than two parents")
        with self.subTest("hidden by a mark that only git can read"):
            (self.repo / ".git/shallow").write_text(self.git("rev-parse", "HEAD") + " x\n")
            self.assertEqual(self.git("log", "-1", "--format=%P"), "")
            self.assertRed("::error::A merge commit with more than two parents")
            (self.repo / ".git/shallow").unlink()
        with self.subTest("hidden by a replaced commit"):
            self.git("replace", "--graft", "HEAD", self.base)
            self.assertEqual(self.git("log", "-1", "--format=%P"), self.base)
            self.assertRed("::error::A merge commit with more than two parents")

    def test_unreadable_commit_is_red(self):
        # gitleaks itself exits 0 when git fails underneath it.
        self.commit({"app.txt": "hello\n"})
        blob = self.git("rev-parse", "HEAD:app.txt")
        (self.repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
        self.assertRed("::error::The scan itself failed")

    def test_broken_config_on_the_base_is_red(self):
        self.base = self.commit({".gitleaks.toml": "[[[\n"})
        self.commit({"app.txt": "hello\n"})
        self.assertRed("::error::The scan itself failed")

    def test_scanner_that_does_not_arrive_is_red(self):
        self.commit({"app.txt": "hello\n"})
        for body in ("exit 22", 'echo wrong > "$out"'):
            with self.subTest(body), self.curl(body) as path:
                self.assertRed("::error::gitleaks could not be downloaded", HOME=str(self.dir), PATH=path)

    def test_cache_that_cannot_be_written_does_no_harm(self):
        self.scan()  # fills the shared cache
        self.commit({"app.txt": "hello\n"})
        no_home = self.dir / "file"
        no_home.touch()
        with self.curl(f'cp "{HOME}"/.cache/gitleaks-*.tar.gz "$out"') as path:
            self.assertGreen(HOME=str(no_home), PATH=path)

    @contextlib.contextmanager
    def curl(self, body):
        """A PATH whose curl runs `body` with the wanted file in $out, and proof that it was called."""
        with tempfile.TemporaryDirectory(dir=self.dir) as bin_dir:
            curl = Path(bin_dir, "curl")
            curl.write_text('#!/bin/bash\ntouch "$0.called"\nwhile [ "$1" != -o ]; do shift; done\n'
                            f'out=$2\n{body}\n')
            curl.chmod(0o755)
            yield f"{bin_dir}:{os.environ['PATH']}"
            self.assertTrue(Path(bin_dir, "curl.called").exists())


if __name__ == "__main__":
    unittest.main()
