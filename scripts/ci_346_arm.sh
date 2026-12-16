#!/bin/bash
# Run only on a separately approved disposable candidate. No dispatch or upload.
set -eu
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_OS:-}" == macOS ]] || exit 64
[[ "${PINNED_SHA:?}" == "$GITHUB_SHA" && "$(git rev-parse HEAD)" == "$PINNED_SHA" ]] || exit 65
[[ "$CI_ISOLATION_INSTALL_PROFILE" == pip-no-cache-v1 ]] || exit 66
case "$CI_ISOLATION_ROUND" in
  1|3) single=first; dual=second ;;
  2) single=second; dual=first ;;
  *) exit 67 ;;
esac
cd_root=$(pwd -P)
dir=$(cd "$1" && pwd -P)
temp_root=$(cd "$RUNNER_TEMP" && pwd -P)
[[ "$dir" == "$temp_root/"* && "$dir/" != "$cd_root/"* ]] || exit 68
plan="$dir/collect.json"
cli=(python -I scripts/ci_346_diagnostic.py)
case "$GITHUB_JOB" in
  collect) exec "${cli[@]}" collect "$plan" --history "$dir/history.json" --history-sha256 "${HISTORY_SHA256:?}" ;;
  "${single}_full") arm=full ;;
  "${dual}_zero") arm=0 ;;
  "${dual}_one") arm=1 ;;
  *) exit 69 ;;
esac
exec "${cli[@]}" run "$plan" "$arm" "$dir/$GITHUB_JOB.json"
