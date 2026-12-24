#!/usr/bin/env bash
# Usage: scripts/ci/test-check-installers.sh
#
# Feeds scripts/ci/check-installers.sh a set of deliberately-broken installer
# fixtures (and a missing-required-tool scenario) and asserts it reports the
# right exit code and RESULT line for each — i.e. the gate itself correctly
# distinguishes "fails" from "could not check" and never passes a bad
# installer. Runs fixtures in parallel to stay well under a minute.
# Ends with a line of the form "RESULT: n passed, m failed".

set -uo pipefail

PASS=0
FAIL=0

pass() { PASS=$((PASS + 1)); printf 'PASS: %s\n' "$1"; }
fail() { FAIL=$((FAIL + 1)); printf 'FAIL: %s\n' "$1"; }

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
check_script="$repo_root/scripts/ci/check-installers.sh"

# shellcheck disable=SC2016 # fixture text, not meant to expand here
VALID_BODY='#!/bin/sh
MECHA10_API_URL="${MECHA10_API_URL:-https://mecha.industries/api}"
MECHA10_INSTALL_DIR="${MECHA10_INSTALL_DIR:-$HOME/.local/bin}"
main() {
    mkdir -p "$MECHA10_INSTALL_DIR"
    : "no real download in this fixture"
}
main "$@"
'

run_fixture() {
    name="$1"
    content="$2"
    expect_fail="$3"

    tmp=$(mktemp -d)
    file="$tmp/install.sh"
    printf '%s' "$content" > "$file"

    out=$(timeout 60 bash "$check_script" "$file" 2>&1)
    status=$?

    result_line=$(echo "$out" | grep '^RESULT: ')
    ok=1
    if [ "$expect_fail" -eq 1 ] && [ "$status" -eq 0 ]; then
        ok=0
    fi
    if [ "$expect_fail" -eq 0 ] && [ "$status" -ne 0 ]; then
        ok=0
    fi
    if [ -z "$result_line" ]; then
        ok=0
    fi

    if [ "$ok" -eq 1 ]; then
        pass "$name: exit=$status (expected_fail=$expect_fail), $result_line"
    else
        fail "$name: exit=$status (expected_fail=$expect_fail), output: $out"
    fi

    rm -rf "$tmp"
}

test_empty() {
    run_fixture "empty-file" "" 1
}

test_wrong_shebang() {
    content='#!/usr/bin/env bash
main() { :; }
main "$@"
'
    run_fixture "wrong-shebang" "$content" 1
}

test_syntax_error() {
    content='#!/bin/sh
main() {
    if [ 1 -eq 1
}
main "$@"
'
    run_fixture "syntax-error" "$content" 1
}

test_sources_other_file() {
    # shellcheck disable=SC2016 # fixture text, not meant to expand here
    content='#!/bin/sh
. "$HOME/.mecha10-lib.sh"
main() { :; }
main "$@"
'
    run_fixture "sources-other-file" "$content" 1
}

test_last_line_not_main() {
    content='#!/bin/sh
main() { :; }
main "$@"
echo done
'
    run_fixture "last-line-not-main" "$content" 1
}

test_top_level_side_effects_before_main() {
    content='#!/bin/sh
echo "running before main" >&2
main() { :; }
main "$@"
'
    run_fixture "top-level-side-effects-before-main" "$content" 1
}

test_valid_installs_nothing_real() {
    run_fixture "valid-fixture-sanity" "$VALID_BODY" 1
}

test_missing_tool() {
    fakepath_dir=$(mktemp -d)
    for tool in sh bash cp mkdir cat grep head tail wc sed printf mktemp rm kill sleep timeout tr cut seq; do
        real="$(command -v "$tool" 2>/dev/null || true)"
        [ -n "$real" ] && ln -sf "$real" "$fakepath_dir/$tool"
    done

    tmp=$(mktemp -d)
    file="$tmp/install.sh"
    printf '%s' "$VALID_BODY" > "$file"

    out=$(PATH="$fakepath_dir" timeout 60 bash "$check_script" "$file" 2>&1)
    status=$?
    result_line=$(echo "$out" | grep '^RESULT: ')

    if [ "$status" -ne 0 ] && echo "$result_line" | grep -qE '[1-9][0-9]* could not check'; then
        pass "missing-tool (no python3/dash on PATH): exit=$status, $result_line"
    else
        fail "missing-tool: expected non-zero exit and a non-zero could-not-check count, got exit=$status, output: $out"
    fi

    rm -rf "$tmp" "$fakepath_dir"
}

results=$(mktemp -d)
test_empty                               > "$results/1.out" 2>&1 &
test_wrong_shebang                       > "$results/2.out" 2>&1 &
test_syntax_error                        > "$results/3.out" 2>&1 &
test_sources_other_file                  > "$results/4.out" 2>&1 &
test_last_line_not_main                  > "$results/5.out" 2>&1 &
test_top_level_side_effects_before_main  > "$results/6.out" 2>&1 &
test_valid_installs_nothing_real         > "$results/7.out" 2>&1 &
test_missing_tool                        > "$results/8.out" 2>&1 &
wait

cat "$results"/*.out
PASS=$(grep -h -c '^PASS: ' "$results"/*.out | awk '{s+=$1} END {print s+0}')
FAIL=$(grep -h -c '^FAIL: ' "$results"/*.out | awk '{s+=$1} END {print s+0}')
rm -rf "$results"

echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
