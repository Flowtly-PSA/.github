"""Reads the pull request of this run from the API: a re-run replays the old event, the API is live."""
import http.client
import itertools
import json
import os
import sys
import urllib.request


def finish(problems):
    """One annotation per problem. A check that found none is green."""
    for problem in problems:
        print("::error::" + problem.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A"))
    sys.exit(1 if problems else 0)


def _get(path=""):
    env = os.environ
    request = urllib.request.Request(
        f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/pulls/{env['PR_NUMBER']}{path}",
        headers={"Authorization": f"Bearer {env['GH_TOKEN']}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except (OSError, ValueError, http.client.HTTPException) as error:
        finish([f"The pull request could not be read ({error}), so nothing was checked."])


def listed(kind, count):
    items = []
    for page in itertools.count(1):
        if len(items) >= count:
            return items
        more = _get(f"/{kind}?per_page=100&page={page}")
        if not more:
            finish([f"GitHub listed only {len(items)} of {count} {kind}, so nothing was checked."])
        items += more


def read():
    """The pull request, with the `messages` of its commits."""
    if not os.environ["PR_NUMBER"]:
        finish(["This check works on pull_request events only."])
    pr = _get()
    pr["messages"] = [c["commit"]["message"] for c in listed("commits", pr["commits"])]
    return pr
