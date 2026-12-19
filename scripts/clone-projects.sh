#!/usr/bin/env bash
# Clone the five KMP_template_* repositories from GitHub INTO the repository root, one directory per repository.
# Directories that already exist are skipped. Needs only git.
# Usage: scripts/clone-projects.sh [--bench-start]
#   --bench-start  also check out (detached) the benchmark start commits in the clones. Existing clones are
#                  checked out too, but only if their working tree is clean.
set -u
ROOT="$(unset CDPATH; cd -P -- "$(dirname "$0")/.." && pwd -P)" || exit 2
OWNER="TarasovVP"
bench=0
case "${1:-}" in
  "") ;;
  --bench-start) bench=1 ;;
  *) echo "usage: $0 [--bench-start]" >&2; exit 2 ;;
esac

start_commit() {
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
    git -C "$dir" checkout -q --detach "$(start_commit "$name")" || { echo "FAILED: checkout $name" >&2; fail=1; continue; }
    echo "  $name at $(git -C "$dir" rev-parse --short HEAD)"
  fi
done
exit "$fail"
