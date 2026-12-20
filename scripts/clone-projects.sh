#!/usr/bin/env bash
# Clone the five KMP_template_* repositories from GitHub INTO the repository root, one directory per repository.
# Directories that already exist are skipped. Needs only git.
# Usage: scripts/clone-projects.sh [--bench-start]
#   --bench-start  also put each clone on the branch bench/os-version at the benchmark start commit (a run commits
#                  onto the checked-out branch, and kmp-sdk refuses a detached HEAD). The branch is created if it is
#                  missing; an existing one is only checked out when it already points at the start commit, never
#                  reset. Existing clones are touched only if their working tree is clean.
# For tests: KMP_SDK_BENCH_COMMIT_<SHARED|ANDROID|IOS|DESKTOP|WEB> replaces a start commit.
set -u
ROOT="$(unset CDPATH; cd -P -- "$(dirname "$0")/.." && pwd -P)" || exit 2
OWNER="TarasovVP"
bench=0
case "${1:-}" in
  "") ;;
  --bench-start) bench=1 ;;
  *) echo "usage: $0 [--bench-start]" >&2; exit 2 ;;
esac

BENCH_BRANCH="bench/os-version"

start_commit() {
  local override="KMP_SDK_BENCH_COMMIT_$(echo "${1#KMP_template_}" | tr '[:lower:]' '[:upper:]')"
  if [ -n "${!override:-}" ]; then echo "${!override}"; return; fi
  case "$1" in
    KMP_template_shared)  echo a031942b64f6556f21667821a6f89653fcde163b ;;
    KMP_template_android) echo b732ba318434f62a5fb17591fbec353016ee1c06 ;;
    KMP_template_ios)     echo 23532b4990c74963e912c54fecaba124fddfa96b ;;
    KMP_template_desktop) echo bc570731ff1324da14c00046ba1ad0a7bce31025 ;;
    KMP_template_web)     echo 224446570dfa3ce499451d7bbf29327f775f6080 ;;
  esac
}

fail=0
for name in KMP_template_shared KMP_template_android KMP_template_ios KMP_template_desktop KMP_template_web; do
  dir="$ROOT/$name"
  if [ -e "$dir" ]; then
    echo "skip $name: $dir already exists"
  else
    echo "clone $name"
    git clone "https://github.com/$OWNER/$name.git" "$dir" || { echo "FAILED: $name" >&2; fail=1; continue; }
  fi
  if [ "$bench" = 1 ]; then
    if [ -n "$(git -C "$dir" status --porcelain)" ]; then
      echo "FAILED: $name has uncommitted changes, not checking out" >&2; fail=1; continue
    fi
    start="$(start_commit "$name")"
    if git -C "$dir" show-ref --verify --quiet "refs/heads/$BENCH_BRANCH"; then
      if [ "$(git -C "$dir" rev-parse "refs/heads/$BENCH_BRANCH")" != "$(git -C "$dir" rev-parse "$start^{commit}")" ]; then
        echo "FAILED: $name: branch $BENCH_BRANCH exists and is not at the start commit; not touching it" >&2
        fail=1; continue
      fi
      git -C "$dir" checkout -q "$BENCH_BRANCH" || { echo "FAILED: checkout $name" >&2; fail=1; continue; }
    else
      git -C "$dir" checkout -q -b "$BENCH_BRANCH" "$start" || { echo "FAILED: checkout $name" >&2; fail=1; continue; }
    fi
    echo "  $name on $BENCH_BRANCH at $(git -C "$dir" rev-parse --short HEAD)"
  fi
done
exit "$fail"
