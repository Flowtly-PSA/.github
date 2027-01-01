# GitHub Actions cost conventions

**Read this before adding or editing any `.github/workflows/*.yml`.**

Every active Flowtly repo is **private**, so *every* Actions minute is billed and
rounded up to the whole minute **per job**. Parallel/matrix jobs each bill
separately, so a 3-job workflow that runs 16 min wall-clock bills ~48 min. The
cheapest run is the one that never needed to happen. Optimise for *fewer runs*
first, *faster runs* second.

## Rules for any new or edited workflow

1. **Trigger on `pull_request`, never bare `on: push`.** `on: push` fires on
   every commit to every branch (including throwaway/WIP branches) and on the
   post-merge push too — usually double the runs you want. Use:
   ```yaml
   on:
     pull_request:
       branches: [main, preprod]
       types: [opened, synchronize, reopened, ready_for_review]
   ```

2. **Always add a `concurrency` block with `cancel-in-progress: true`** for test/
   lint/build workflows, so pushing a new commit cancels the superseded run:
   ```yaml
   concurrency:
     group: <workflow>-${{ github.event.pull_request.number || github.ref }}
     cancel-in-progress: true
   ```
   **Exception:** deploy workflows keep `cancel-in-progress: false` — never kill a
   running deploy. Serialize them instead (same `group`, cancel false).

3. **Skip drafts:** `if: github.event.pull_request.draft == false` (plus a
   `workflow_dispatch` escape hatch) on each job.

4. **Dependencies.** `npm ci` (never `npm install`). No `cache: npm` on our runners,
   unless `npm ci` is slow there and you measured that the cache pays: its upload
   often took longer than the install. Where `package.json` names a
   `packageManager`, `setup-node` caches by itself: set `package-manager-cache: false`. Cache Playwright/Cypress browser binaries with
   `actions/cache@v4` on `~/.cache/ms-playwright`.

5. **`paths:` / `paths-ignore:` filters — but ONLY on non-required checks.** A
   required status check that is skipped by a path filter leaves the PR stuck on
   "Expected — waiting for status" forever. Check branch protection first
   (`gh api repos/<org>/<repo>/branches/<branch>/protection/required_status_checks`).
   For required checks, gate *steps* inside the job (e.g. `dorny/paths-filter`)
   instead of the trigger, so the job still reports success.

6. **Don't duplicate work across workflows.** Unit tests, lint, typecheck, and
   smoke tests for one repo belong in *one* PR-gate workflow sharing a single
   checkout + cached install — not separate files that each reinstall deps.

7. **Scheduled crons: pick the slowest cadence that still works.** A KB/doc sync
   or content job almost never needs sub-hourly latency. Add `workflow_dispatch`
   for on-demand runs instead of a tight `*/15`/`*/30` schedule. **Pause the
   schedule entirely when the downstream job is known-broken** (e.g. depleted API
   credits) — a cron that no-ops still bills a runner every fire.

8. **Never macOS or Windows; prefer the self-hosted fleet over `ubuntu-*`.** macOS
   bills 10× and Windows 2×, and Android/most builds run fine on Linux — only
   reach for macOS when you genuinely need Xcode. Between the two Linux options,
   `runs-on: [self-hosted, Linux, X64]` bills nothing and `ubuntu-*` bills at 1×,
   so self-hosted is the default for new work; as of 2026-09-03 nearly every
   workflow in the org runs there. Two things to know before you use it:
   `flowtly-app-backend` additionally requires a pool label (`physical` or
   `db-capable`) and `timeout-minutes` on every self-hosted job, enforced by its
   own test; and the fleet does not ship everything GitHub's image does, so a
   workflow that calls a binary must install it. `flowtly-global/docs/RUNNERS.md`
   lists the runners, what each label gates, and the gaps. Staying on `ubuntu-*`
   is still right for a job that must not depend on the fleet it reports on, or
   that needs something the fleet lacks — say so in a comment when you do.

## Checklist when reviewing a workflow change

- [ ] `pull_request` trigger (not bare `push`), draft-skipped
- [ ] `concurrency` + `cancel-in-progress: true` (false only for deploys)
- [ ] `npm ci`, browser caching, no `cache: npm` on our runners unless measured
- [ ] No path filter on a *required* check
- [ ] Not re-running something another workflow already does
- [ ] Crons at the slowest acceptable cadence; paused if downstream is down
- [ ] Self-hosted runner where possible, `ubuntu-*` otherwise — never macOS/Windows
- [ ] If self-hosted: every binary the job calls is installed by the job
