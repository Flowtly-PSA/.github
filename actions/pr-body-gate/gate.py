"""Refuses a bug fix whose pull request does not record why the bug got through. See ../README.md

Only the record is checked. Whether it is any good stays with the reviewer.
"""
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pull_request  # noqa: E402

FIX = re.compile(r"fix(\([^)]*\))?!?:\s*\S", re.IGNORECASE)
TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec)/"
    r"|\.(test|spec)\.[cm]?[jt]sx?$"
    r"|Test\.php$"
    r"|(^|/)test_[^/]*\.py$"
    r"|_test\.(py|go)$",
    re.IGNORECASE)
MIN_CHARS = 40  # a sentence; an empty field or a leftover placeholder is shorter

# `Name:` at the start of a line, also bold, as a heading or in a list. The value runs to the next
# blank line or field. A list item opens a field only when its name is bold.
START = r"[ \t]*(?:[-*+][ \t]+)?(?:\**|#{1,6}[ \t]*)"
ANY_FIELD = r"[ \t]*(?:[-*+][ \t]+(?=\*\*))?(?:\**|#{1,6}[ \t]*)[A-Za-z][\w -]*\**[ \t]*:"


def has_field(name):
    match = re.search(rf"^{START}{re.escape(name)}\**[ \t]*:(.*(?:\n(?![ \t]*\n)(?!{ANY_FIELD}).*)*)",
                      body, re.MULTILINE | re.IGNORECASE)
    return bool(match) and len(match.group(1).strip("* \t\n")) >= MIN_CHARS


pr = pull_request.read()
body = (pr["body"] or "").replace("\r\n", "\n")
if not any(FIX.match(subject) for subject in [pr["title"], *pr["messages"]]):
    pull_request.finish([])

problems = []
if not has_field("Escape"):
    problems.append("This is a fix, so its body needs a line `Escape:` that says in a sentence which check "
                    "should have caught the bug and why it did not.")
for name in filter(None, map(str.strip, os.environ["EXTRA_FIELDS"].splitlines())):
    if not has_field(name):
        problems.append(f"This is a fix, so its body needs a line `{name}:` with a full sentence.")
files = pull_request.listed("files", pr["changed_files"])
if not any(TEST_PATH.search(file["filename"]) for file in files) and not has_field("No regression test"):
    problems.append("This fix changes no test file. Add the test that would have caught the bug, or a line "
                    "`No regression test:` that says in a sentence why there cannot be one.")
pull_request.finish(problems)
