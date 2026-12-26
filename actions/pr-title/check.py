"""Refuses a title that is no Conventional Commit, and commits with an AI author line. See ../README.md"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pull_request  # noqa: E402

TYPES = "feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert"
AI_AUTHOR = re.compile(
    r"^[ \t]*co-authored-by:.*\b(claude|anthropic|copilot|codex|openai|gemini|cursor)\b"
    r"|^claude-session:|^\W*generated with \[?claude code", re.IGNORECASE | re.MULTILINE)

pr = pull_request.read()
problems = []
if not re.match(rf"({TYPES})(\([^()]+\))?!?: \S", pr["title"]):
    problems.append("The title is not in the Conventional Commits form `type(scope): description`. "
                    f"The scope is optional, the type is one of {TYPES.replace('|', ', ')}.")
if any(AI_AUTHOR.search(message) for message in pr["messages"]):
    problems.append("A commit message has an AI author line. Remove that line from the commit.")
pull_request.finish(problems)
