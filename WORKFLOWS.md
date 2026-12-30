# Reusable workflows

The shared checks (secret scan, pull request title and body) are actions, not workflows:
see [actions/README.md](actions/README.md).

Two reusable workflows live in `.github/workflows/` here. Every setting is in the reusable file; a
repository adopts one by adding the small caller below. Auto-merge defaults to the isolated
self-hosted `ci-control-merge` pool; stale-PR maintenance keeps the `general` pool. GitHub-hosted
runners are not used by private repositories. A caller can choose another pool with the optional
`runner-labels` input, a JSON label array. There is no fallback if the selected pool is offline.
Auto-merge requires `gh`, `jq`, Python 3 and PyYAML on its control workers. A **public** caller must
pass `runner-labels: '["ubuntu-latest"]'` explicitly: public-repository code must never run on our
own machines, and public repositories do not consume hosted minutes.

For either reusable workflow, add alongside `uses`:

```yaml
with:
  runner-labels: '["self-hosted", "Linux", "X64", "db-capable"]'
```


## Stale pull requests

`stale-prs.yml` marks a pull request `stale` after 14 days without activity and closes it 16 days
later, about 30 days in all. Any new activity removes the label. The `keep-open` label exempts a
pull request, as do drafts and Dependabot pull requests (label `dependencies`). Branches are never deleted, so a closed pull request can be reopened. Issues are not
touched.

`.github/workflows/stale.yml` in the adopting repository:

```yaml
name: Stale pull requests

on:
  schedule:
    - cron: "17 6 * * 1"
  workflow_dispatch:

jobs:
  stale:
    uses: Flowtly-PSA/.github/.github/workflows/stale-prs.yml@main
    permissions:
      actions: write
      issues: write
      pull-requests: write
```

## Auto-merge

`dependabot-auto-merge.yml` (the name predates the second path) enables auto-merge (squash) on two
kinds of pull request:

- a Dependabot pull request whose highest update is minor or patch. That covers security updates and
  grouped pull requests on the same terms; a semver-major update is never auto-merged.
- any other non-draft pull request whose author (not whoever pushed last, and not a bot) holds
  write, maintain or admin on the repository, read live from the API rather than from the event's
  `author_association`, which hides private org membership; from a branch of the same repository, except a
  `steward/*` branch, which steward merges itself, or a promotion (a `preprod` or
  `promote/*` head), which `/flowtly:release` merges as a merge commit.

Converting a pull request to draft disables its auto-merge, so draft means "do not merge". It refuses,
with a warning in the run log, when the base branch has no required status check in branch protection
or a ruleset, because `gh pr merge --auto` would then merge at once, before CI. On the trusted path
it also refuses a pull request that is already mergeable while a check on its head was skipped (CI
skipped while it was a draft); the next push arms it.

GitHub's auto-merge waits only for required checks, so a non-required check that fails after arming
would not stop the merge. The job therefore arms only when every workflow run on the head has
finished and none of its jobs failed, was cancelled or timed out, as steward's
`merge.py` refuses a red check. It reads the runs once and never waits for them (.github#27). Each
workflow is judged per event by its newest run that did not skip
outright, at its latest attempt, so a draft-era run or a superseded one is not the verdict. A head
with no workflow run is refused too. A red check refuses with a warning; a
re-run that turns it green does not re-arm (no `pull_request` event fires), so push again or merge by
hand. While any run on the head is unfinished (a superseded or late run counts), the job arms
nothing (and disables auto-merge if an earlier head left it armed, as it does on a red check or no run), logs "Checks still running, will be run again" and ends with a successful step of that name.
`auto-merge-rerun.sh` (flowtly-global `tools/`, called from a fleet pass) reruns
that one job, once per head and set of finished runs, when the pull request is still open, not a
draft, on the same head, and the head's other runs have all finished at least 2 minutes ago. A run held
unfinished for 6 hours (an approval gate) is called out in the log; nothing merges until it finishes. A
new pull request with no workflow run at all on its head yet (CI not created) is refused with a warning
and is not rerun: push again or reopen it. A rerun
keeps write rights for its token but carries the first run's event payload (probed 2026-12-29,
.github#34), so the job reads draft state, head, base branch and merge state live and never from the payload; a pull
request retargeted since then meets the rules of its new base. Only GitHub Actions jobs are seen: commit statuses and other apps' check runs are out of scope,
because callers grant no `checks: read`. Where the base branch has a merge queue, it arms nothing
and exits with a notice: armed with `GITHUB_TOKEN`, the queue entry belongs to `github-actions[bot]`,
GitHub starts no `merge_group` run for it, and it holds the head of the queue until the check timeout
(flowtly-app-backend#9225). A person queues those pull requests.

No job of this workflow runs longer than 5 minutes (`timeout-minutes: 5`; the arming and the
deploy steps 2 each) and none holds a runner while CI runs. Where the repository has not switched native
auto-merge on, the log says so and the job ends green. It runs on the isolated `ci-control-merge`
pool so it cannot occupy the general runners. Self-hosted execution adds no GitHub-hosted runner
minutes.

The organization pool has two services on the existing marketing host, each with a 512 MiB
memory soft limit, 1 GiB hard limit, 128 MiB swap cap and half a CPU quota. They carry neither
`general` nor `marketing`. The **CI merge control** runner group excludes public repositories
and permits only jobs defined by this reusable workflow at `refs/heads/main`. The existing
backend repository-scoped control runner remains available to that repository. All workers
provide `gh`, `jq`, Python 3 and PyYAML; no checkout of caller code is needed.

Changing the runner pool preserves the all-checks gate, trusted-author and Dependabot rules,
head-SHA match, draft handling, and post-merge deployment dispatch. The input override still
allows a caller with different infrastructure to select its own pool.

Known exception: `flowtly-subscriptions` gates its caller behind a Dependabot-only BP-24 job, so its
other pull requests are never auto-merged. That is deliberate (fail-safe).

Auto-merge adds no privilege: no base branch requires an approving review, so anyone with write access
could already merge a green pull request by hand. It does make that silent: a push by another writer to
an armed pull request merges on green without the author seeing it. Where that is not acceptable,
require approving reviews on the base branch; auto-merge then waits for them.

The repository must allow auto-merge (Settings, General, "Allow auto-merge"); where it does not, the
job says so in its log and ends without arming.

After arming, the job dispatches each workflow the push would have run: CI workflows first, then the
deploy-named ones (`*deploy*`, `*publish*`, `*release*`), so a deploy that gates on its commit's CI
check-run finds it queued (Flowtly-PSA/.github#14). A merge made with `GITHUB_TOKEN` creates no push
run, so without this step the default branch moves and production does not
(flowtly-orchestration#947). It looks only when a deploy-named workflow would run; a pull request that
deploys nothing gets no dispatch at all. It waits for the merge (three looks, 10 seconds apart) only for a
pull request that was CLEAN or HAS_HOOKS when armed, which merges within seconds. Any other state
(BLOCKED on a review, BEHIND) merges later, when the job has ended, and nothing dispatches its deploy
from here: `auto-merge-rerun.sh` reruns this job for a pull request merged in the last 24 hours
that has no run at its merge commit, and that rerun does the dispatch. A run that finds the pull request
already merged (a push replaced the run after the merge, or a rerun after it) does the dispatch.
`workflow_dispatch` is exempt from that rule, so every workflow that runs on a push to the default
branch, CI included, must declare `workflow_dispatch:` among its triggers. Without it, auto-merge still works and the run log carries
a warning naming what is missing. The caller must grant `actions: write`: without it the job cannot
read the head's workflow runs and arms nothing.

A dispatch is not always a replay of the push. A workflow whose dispatch does something its push does
not, such as flowtly-app-backend's `infra-gcp.yml` (plans on push, applies the whole Terraform root on
dispatch), carries the line `# auto-merge: do-not-dispatch` and is never dispatched after a merge; the
run log says so (#25). Run it by hand when the merge needs it.

`.github/workflows/dependabot-auto-merge.yml` in the adopting repository:

```yaml
name: Dependabot auto-merge

on:
  pull_request:
    types: [opened, reopened, synchronize, ready_for_review, converted_to_draft]

jobs:
  auto-merge:
    uses: Flowtly-PSA/.github/.github/workflows/dependabot-auto-merge.yml@main
    permissions:
      contents: write
      pull-requests: write
      actions: write
```

## `dependabot.yml` template

`.github/dependabot.yml`; list every directory that holds a `package.json` under `directories`.

```yaml
version: 2
updates:
  - package-ecosystem: npm
    directories:
      - "/"
    schedule:
      interval: monthly
    groups:
      security:
        applies-to: security-updates
        patterns: ["*"]
      minor-patch:
        applies-to: version-updates
        patterns: ["*"]
        update-types: [minor, patch]
      major:
        applies-to: version-updates
        patterns: ["*"]
        update-types: [major]

  - package-ecosystem: github-actions
    directory: "/"
    schedule:
      interval: monthly
    groups:
      github-actions:
        patterns: ["*"]
```
