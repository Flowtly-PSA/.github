# Shared checks

Three composite actions. Your repository names the job, so the name of a required check stays yours.
They need a Linux x64 runner with bash, curl, Python 3 and git 2.38 or newer, and no secret. A check
that cannot look (no base commit, a history cut short by a shallow clone, a failed download, an API
error) is red.

```yaml
name: Secret scan
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review, edited]
concurrency:
  group: secret-scan-${{ github.event.pull_request.number }}
  cancel-in-progress: true
permissions:
  contents: read
jobs:
  scan:
    name: Secret scan
    if: github.event.pull_request.draft == false
    runs-on: ubuntu-latest # in a private repository: the labels of your own runner
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
      - uses: Flowtly-PSA/.github/actions/secret-scan@checks-v2
```

```yaml
name: Pull request text
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review, edited]
concurrency:
  group: pull-request-text-${{ github.event.pull_request.number }}
  cancel-in-progress: true
permissions:
  contents: read
  pull-requests: read
jobs:
  text:
    if: github.event.pull_request.draft == false
    runs-on: ubuntu-latest # in a private repository: the labels of your own runner
    timeout-minutes: 5
    steps:
      - uses: Flowtly-PSA/.github/actions/pr-title@checks-v2
      - uses: Flowtly-PSA/.github/actions/pr-body-gate@checks-v2
```

Keep `edited` in the list: it is the only event when a title, a body or the base branch changes. Without
it, a pull request scanned against one branch can be pointed at another and keep its green check. The
workflow file itself comes from the change, as in every `pull_request` check: review changes to it.

The title check and the body gate read every commit message, and GitHub lists at most 250. A longer pull
request is red: skip that job for merges between long-lived branches.

## secret-scan

Looks at every commit of the pull request, or of the push when called on `push`, and at what they add to
the base branch together. It does not look at the rest of the tree. Any other event, `workflow_dispatch`
included, is red unless you pass `base` and `head`, so leave those triggers out. It refuses:

- a secret that [gitleaks](https://github.com/gitleaks/gitleaks) finds, also when a later commit removes it
  or when a line that was there before is needed to see it, as in a private key;
- a new file named `.env`, `.env.*`, `*.tfvars`, `*-key.json`, `*credentials*.json` or
  `keystore.properties`, or anything under `.gcloud/`. Names ending in `.example`, `.dist`, `.sample` or
  `.template` are fine, and so is an edit to a file that is already there;
- a merge commit with more than two parents, because git shows no diff for it.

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
