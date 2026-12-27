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

# Git reads the marks of this checkout, and every commit as it is, not one put in its place by git replace.
unset GIT_SHALLOW_FILE
export GIT_NO_REPLACE_OBJECTS=1
# A runner that stays can keep the shallow mark of an old commit that the server has dropped. Git stops
# at a marked commit without a word, but lists it. So the history is whole when no mark is in it.
[ "$(git rev-parse --is-shallow-repository)" = false ] ||
  git rev-list --end-of-options "$BASE_COMMIT" "$HEAD_COMMIT" |
    awk 'NR == FNR { mark[$0]; next } $0 in mark { cut = 1 } END { exit cut }' "$(git rev-parse --git-path shallow)" - ||
  fail 'This is not a full clone. Run actions/checkout with fetch-depth: 0 before this action.'
base=$(commit "$BASE_COMMIT") || fail 'The base commit is not in this clone, so there is nothing to compare with.'
head=$(commit "$HEAD_COMMIT") || fail 'The head commit is not in this clone, so there is nothing to scan.'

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
git show "$base:.gitleaksignore" 2>/dev/null | sed 's/[[:space:]]*$//' > "$work/ignore" || true
git show "$base:.gitleaks.toml" > "$work/config.toml" 2>/dev/null ||
  printf '[extend]\nuseDefault = true\n' > "$work/config.toml"

# The checkout belongs to the change, and its .gitattributes and .gitleaksignore would count there.
# This empty repository borrows only the objects.
objects=$(git rev-parse --path-format=absolute --git-path objects)
cd "$work"
# Nor does a git setting, a git template or the language of the runner count: with color.ui=always
# gitleaks sees no diff.
unset "${!GIT_CONFIG_@}"
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null LC_ALL=C
git init --quiet --bare --template= repo
mkdir -p repo/objects/info
echo "$objects" > repo/objects/info/alternates

# Counted here, where no shallow mark of the checkout can hide a parent.
[ "$(git -C repo rev-list --count "$base..$head")" -gt 0 ] ||
  fail 'There is no commit between base and head, so nothing was scanned.'
# Git shows no diff for such a merge, and no error either.
[ "$(git -C repo rev-list --count --min-parents=3 "$base..$head")" = 0 ] ||
  fail 'A merge commit with more than two parents cannot be scanned. Merge one branch at a time.'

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

# A key can be completed by a line that shows nothing alone. So each file a commit changes is also read
# whole, as that commit has it (new) and as each parent had it, both as commits of their own in refs/whole.
git -C repo log --raw -c --no-renames --no-abbrev --format='commit %H' "$base..$head" "$result" |
  awk -F '\t' '
    /^commit / { commit = substr($0, 8) }
    /^:/ {
      sub(/^:+/, ""); k = int(split($1, f, " ") / 2)
      for (i = 1; i <= k; i++) if (f[i] != "000000") {
        side = commit (i < k ? " parent " i : " new")
        file[side, ++files[side]] = "M " f[i] " " f[k + i] " " $2
      }
    }
    END {
      for (side in files) {
        printf "commit refs/whole/%d\ncommitter s <s> 0 +0000\ndata %d\n%s\n", ++n, length(side), side
        for (i = 1; i <= files[side]; i++) print file[side, i]
        print ""
      }
    }' |
  git -C repo fast-import --quiet ||
  fail 'The scan itself failed: git could not read the changed files.'
git -C repo log --glob=refs/whole --format='%H %s' > whole

printf '%s' '{{ range . }}{{ .Commit }} {{ sha256sum .Secret }} {{ .File | replace "\n" "?" | replace "\r" "?" }}:{{ .RuleID }}:{{ .StartLine }}{{ "\n" }}{{ end }}' > template
status=0
# Git leaves out what it takes for binary and what only moved. Neither may hide a secret.
./gitleaks git repo --log-opts="--remerge-diff --text --no-renames $base..$head $result --glob=refs/whole" \
  --config=config.toml --ignore-gitleaks-allow --no-banner --log-level=error --exit-code=99 \
  --report-format=template --report-template=template --report-path=secrets 2> errors || status=$?
# gitleaks exits 0 when git fails underneath it, and says so only on stderr.
if [ -s errors ] || { [ "$status" != 0 ] && [ "$status" != 99 ]; }; then
  cat errors
  fail 'The scan itself failed. That is not a finding, and nothing is known to be clean.'
fi
# Every finding on an added line counts, and in a whole file only what no parent had.
awk '
  read == 0 { exempt[$0]; next }
  read == 1 { of[$1] = $2; side[$1] = $3; next }
  { where = substr($0, length($1 $2) + 3); key = of[$1] " " $2 " " where; sub(/[0-9]+$/, "", key) }
  read == 2 { if (side[$1] == "parent") had[key]; next }
  side[$1] != "parent" && !(key in had) && !(where in exempt) {
    line = where "  in " (of[$1] ? of[$1] : $1); if (!said[line]++) print line
  }' ignore read=1 whole read=2 secrets read=3 secrets >> found
if [ ! -s found ]; then
  echo 'No secret and no credential file name in the new commits.'
  exit 0
fi
sed "s/^/- /; s/  in $result\$/  in the merged result/" found
fail 'This change adds a secret or a credential file name, listed above as file:rule:line. Revoke a real value: a pushed commit stays readable. A false alarm needs that line in .gitleaksignore on the base branch first.'
