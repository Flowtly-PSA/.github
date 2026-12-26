#!/usr/bin/env bash
# Refuses commits in BASE_COMMIT..HEAD_COMMIT that add a secret or a file named like a credential.
# What it refuses and how to exempt a false alarm: ../README.md
set -euo pipefail

version=8.30.1
# From the release's own checksums file. Change it together with the version.
sha256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb

fail() { echo "::error::$1"; exit 1; }
verified() { echo "$sha256  $1" | sha256sum --check --status 2>/dev/null; }
commit() { git rev-parse --verify --quiet --end-of-options "$1^{commit}"; }

[ "$(git rev-parse --is-shallow-repository)" = false ] ||
  fail 'This is not a full clone. Run actions/checkout with fetch-depth: 0 before this action.'
base=$(commit "$BASE_COMMIT") || fail 'The base commit is not in this clone, so there is nothing to compare with.'
head=$(commit "$HEAD_COMMIT") || fail 'The head commit is not in this clone, so there is nothing to scan.'
[ "$(git rev-list --count "$base..$head")" -gt 0 ] ||
  fail 'There is no commit between base and head, so nothing was scanned.'
# Git shows no diff for such a merge, and no error either.
[ "$(git rev-list --count --min-parents=3 "$base..$head")" = 0 ] ||
  fail 'A merge commit with more than two parents cannot be scanned. Merge one branch at a time.'

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Kept between jobs on a runner that stays, checked on every use.
cache="$HOME/.cache/gitleaks-$version.tar.gz"
cp "$cache" "$work/gitleaks.tar.gz" 2>/dev/null || true
if ! verified "$work/gitleaks.tar.gz"; then
  { curl -sSfL --retry 8 --retry-all-errors --retry-delay 5 --max-time 120 --retry-max-time 300 \
      -o "$work/gitleaks.tar.gz" \
      "https://github.com/gitleaks/gitleaks/releases/download/v$version/gitleaks_${version}_linux_x64.tar.gz" &&
    verified "$work/gitleaks.tar.gz"; } ||
    fail 'gitleaks could not be downloaded with the expected checksum, so nothing was scanned.'
  { mkdir -p "$HOME/.cache" && cp "$work/gitleaks.tar.gz" "$cache.$$" && mv "$cache.$$" "$cache"; } 2>/dev/null || true
fi
tar -xzf "$work/gitleaks.tar.gz" -C "$work" gitleaks

# Exemptions come from the base commit: a change cannot clear itself.
git show "$base:.gitleaksignore" > "$work/ignore" 2>/dev/null || true
git show "$base:.gitleaks.toml" > "$work/config.toml" 2>/dev/null ||
  printf '[extend]\nuseDefault = true\n' > "$work/config.toml"

# The checkout belongs to the change, and its .gitattributes and .gitleaksignore would count there.
# This empty repository borrows only the objects.
objects=$(git rev-parse --path-format=absolute --git-path objects)
git init --quiet --bare "$work/repo"
echo "$objects" > "$work/repo/objects/info/alternates"
cd "$work"

# One more commit holds what lands on the base: a secret can appear only when commits come together.
# Exit 1 is a merge conflict, and the tree is there all the same.
tree=$(git -C repo merge-tree --write-tree --no-messages --name-only "$base" "$head") || [ $? = 1 ] ||
  fail 'The scan itself failed: git could not merge head into base.'
result=$(git -C repo -c user.name=scan -c user.email=scan@localhost \
  commit-tree "${tree%%$'\n'*}" -p "$base" -m result)

# --remerge-diff shows what a merge commit adds by itself; plain `git log` shows nothing for one.
git -C repo -c core.quotePath=false log --remerge-diff --no-renames --diff-filter=A --name-only --format= \
  "$base..$head" "$result" -- \
  ':(glob)**/.env' ':(glob)**/.env.*' ':(glob)**/*.tfvars' ':(glob)**/*-key.json' \
  ':(glob)**/*credentials*.json' ':(glob)**/keystore.properties' ':(glob)**/.gcloud/**' \
  ':(exclude,glob)**/*.example' ':(exclude,glob)**/*.dist' \
  ':(exclude,glob)**/*.sample' ':(exclude,glob)**/*.template' > names ||
  fail 'The scan itself failed: git could not read the commits.'
sort -u names | sed 's/$/:credential-file-name:1/' | grep -vxFf ignore > found || [ $? = 1 ]

printf '%s' '{{ range . }}{{ .File | replace "\n" "?" | replace "\r" "?" }}:{{ .RuleID }}:{{ .StartLine }}  in {{ .Commit }}{{ "\n" }}{{ end }}' > template
status=0
# Git leaves out what it takes for binary and what only moved. Neither may hide a secret.
./gitleaks git repo --log-opts="--remerge-diff --text --no-renames $base..$head $result" --config=config.toml \
  --gitleaks-ignore-path=ignore --ignore-gitleaks-allow --no-banner --log-level=error --exit-code=99 \
  --report-format=template --report-template=template --report-path=secrets 2> errors || status=$?
# gitleaks exits 0 when git fails underneath it, and says so only on stderr.
if [ -s errors ] || { [ "$status" != 0 ] && [ "$status" != 99 ]; }; then
  cat errors
  fail 'The scan itself failed. That is not a finding, and nothing is known to be clean.'
fi
if [ "$status" = 0 ] && [ ! -s found ]; then
  echo 'No secret and no credential file name in the new commits.'
  exit 0
fi
sed "s/^/- /; s/  in $result\$/  in the merged result/" found secrets
fail 'This change adds a secret or a credential file name, listed above as file:rule:line. Revoke a real value: a pushed commit stays readable. A false alarm needs that line in .gitleaksignore on the base branch first.'
