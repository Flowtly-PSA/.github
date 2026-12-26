# Shared checks

Three composite actions. Your repository names the job, so the name of a required check stays yours.
They need a Linux x64 runner with bash, curl, Python 3 and git 2.35 or newer, and no secret. A check
that cannot look (no base commit, a shallow clone, a failed download, an API error) is red.

```yaml
name: Secret scan
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review, edited]
permissions:
  contents: read
jobs:
  scan:
    name: Secret scan
    if: github.event.pull_request.draft == false
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
      - uses: Flowtly-PSA/.github/actions/secret-scan@checks-v1
```

```yaml
name: Pull request text
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review, edited]
permissions:
  contents: read
  pull-requests: read
jobs:
  text:
    if: github.event.pull_request.draft == false
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: Flowtly-PSA/.github/actions/pr-title@checks-v1
      - uses: Flowtly-PSA/.github/actions/pr-body-gate@checks-v1
```

Keep `edited` in the list: it is the only event when a title, a body or the base branch changes. Without
it, a pull request scanned against one branch can be pointed at another and keep its green check. The
workflow file itself comes from the change, as in every `pull_request` check: review changes to it.

## secret-scan

Looks at every commit of the pull request, or of the push when called on `push`. For any other event,
pass `base` and `head`. It refuses:

- a secret that [gitleaks](https://github.com/gitleaks/gitleaks) finds, also when a later commit removes it;
- a new file named `.env`, `.env.*`, `*.tfvars`, `*-key.json`, `*credentials*.json` or
  `keystore.properties`, or anything under `.gcloud/`. Names ending in `.example`, `.dist`, `.sample` or
  `.template` are fine, and so is an edit to a file that is already there.

A red check prints each finding as `file:rule:line`. If the value is real, revoke it. If it is a false
alarm, add that line to `.gitleaksignore` on the base branch, in a pull request of its own, then push to
the red one again. A `.gitleaks.toml` on the base branch counts too. Exemptions made by the change itself
and `gitleaks:allow` comments do not. When one long-lived branch is merged into another, the target is the
base, so it needs the line as well.

## pr-title

Refuses a title that is not `type(scope): description` with one of the types feat, fix, docs, style,
refactor, perf, test, build, ci, chore, revert (scope optional, `!` for a breaking change), and any commit
message with an AI author line.

## pr-body-gate

Acts on fixes only: the title or a commit subject starts with `fix:` or `fix(scope):`. The body then needs

- `Escape:` which check should have caught the bug, and why it did not;
- a changed test file, or `No regression test:` and why there cannot be one;
- each field named in the input `extra-fields`, one per line.

Each answer is at least 40 characters. Whether it is a good one is for the reviewer.
