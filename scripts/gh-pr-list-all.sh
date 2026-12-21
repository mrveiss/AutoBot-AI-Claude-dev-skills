#!/usr/bin/env bash
# gh-pr-list-all.sh — source it, then `gh_pr_list_all JQ_FILTER <gh pr list args incl. --json FIELDS>` (#88).
# `gh pr list --limit N` truncates silently: a fixed N under-reads the moment the queue outgrows it, and a count or a
# "is this branch open?" lookup built on it is then wrong with no signal. This reads with a high ceiling
# (GH_PR_LIST_MAX, default 5000; gh pages through GraphQL up to it) and FAILS LOUDLY when the result reaches the
# ceiling, so a truncated set is never used as the full set. Prints the jq filter's output (raw, one result per line).
gh_pr_list_all() {
  local filter=$1 max=${GH_PR_LIST_MAX:-5000} out n
  shift
  out=$(gh pr list "$@" --limit "$max") || { echo "gh pr list failed" >&2; return 1; }
  n=$(jq 'length' <<<"$out") || { echo "gh pr list: unreadable JSON" >&2; return 1; }
  if [ "$n" -ge "$max" ]; then
    echo "gh pr list reached its limit ($max PRs): maybe truncated, refusing to use it (raise GH_PR_LIST_MAX)" >&2
    return 1
  fi
  jq -r "$filter" <<<"$out"
}
