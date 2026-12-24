#!/usr/bin/env bash
# Usage: scripts/ci/test-publish-installers.sh
#
# Exercises scripts/ci/publish-installers.sh against a local fake API
# (127.0.0.1 only, no internet) covering:
#   - unchanged file skipped
#   - changed file published
#   - first upload corrupted -> restore happens and is verified, final live
#     bytes equal the original
#   - a live copy unreachable for either file -> nothing uploaded
#   - one of two live copies unreachable -> neither file uploaded
#   - a live copy that is empty / does not start with "#!/bin/sh" is refused
#   - MECHA10_RELEASE_TOKEN missing is checked before any network call
# The fake server counts every upload request it actually received so tests
# can assert exact upload counts.
# Ends with a line of the form "RESULT: n passed, m failed".

set -uo pipefail

PASS=0
FAIL=0

pass() { PASS=$((PASS + 1)); printf 'PASS: %s\n' "$1"; }
fail() { FAIL=$((FAIL + 1)); printf 'FAIL: %s\n' "$1"; }

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
publish_script="$repo_root/scripts/ci/publish-installers.sh"

# mode:
#   normal            - stores whatever is uploaded, reads back normally
#   bad-readback-once - corrupts only the FIRST upload it receives; every
#                        subsequent upload (e.g. a restore) is stored as-is
#   unreachable       - every GET drops the connection
start_server() {
    mode="$1"
    port="$2"
    state_dir="$3"
    mkdir -p "$state_dir"
    : > "$state_dir/upload_count"

    cat > "$state_dir/server.py" <<'PYEOF'
import http.server, sys, os

PORT = int(sys.argv[1])
STATE_DIR = sys.argv[2]
MODE = sys.argv[3]

def parse_multipart(body, boundary):
    boundary_bytes = ("--" + boundary).encode()
    parts = body.split(boundary_bytes)
    for part in parts:
        if part.startswith(b"\r\n"):
            part = part[2:]
        if not part or part == b"--" or part == b"--\r\n":
            continue
        if b"\r\n\r\n" not in part:
            continue
        headers, data = part.split(b"\r\n\r\n", 1)
        if data.endswith(b"\r\n"):
            data = data[:-2]
        if b'name="file"' in headers:
            return data
    return None

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if MODE == "unreachable":
            self.connection.close()
            return
        path = os.path.join(STATE_DIR, "current" + self.path.replace("/", "_"))
        if os.path.exists(path):
            data = open(path, "rb").read()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        content_type = self.headers.get("Content-Type", "")
        boundary = None
        for piece in content_type.split(";"):
            piece = piece.strip()
            if piece.startswith("boundary="):
                boundary = piece[len("boundary="):].strip('"')
        data = parse_multipart(body, boundary) if boundary else None

        count_path = os.path.join(STATE_DIR, "upload_count")
        with open(count_path, "a") as f:
            f.write("1\n")
        is_first = sum(1 for _ in open(count_path)) == 1

        name = self.path.rsplit("/", 1)[-1]
        readback_name = {
            "install-cli.sh": "/install.sh",
            "install-launcher-cli.sh": "/install-launcher.sh",
        }.get(name, "/" + name)

        if data is None:
            self.send_response(400)
            self.end_headers()
            return

        if MODE == "bad-readback-once" and is_first:
            data = data + b"CORRUPTED"

        with open(os.path.join(STATE_DIR, "current" + readback_name.replace("/", "_")), "wb") as f:
            f.write(data)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass

http.server.HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
PYEOF
    python3 "$state_dir/server.py" "$port" "$state_dir" "$mode" > "$state_dir/server.log" 2>&1 &
    echo $!
}

upload_count() {
    state_dir="$1"
    wc -l < "$state_dir/upload_count" 2>/dev/null || echo 0
}

wait_for_port() {
    port="$1"
    for _ in $(seq 1 50); do
        (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null && exec 3<&- 3>&- && return 0
        sleep 0.1
    done
    return 1
}

test_skip_unchanged() {
    state_dir=$(mktemp -d)
    port=$((20000 + RANDOM % 5000))
    pid=$(start_server normal "$port" "$state_dir")
    wait_for_port "$port" || { fail "skip-unchanged: server did not start"; kill "$pid" 2>/dev/null; return; }

    workdir=$(mktemp -d)
    cp "$repo_root/scripts/install.sh" "$workdir/install.sh"
    cp "$workdir/install.sh" "$state_dir/current_install.sh"
    cp "$repo_root/scripts/install-launcher.sh" "$state_dir/current_install-launcher.sh"

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:$port" MECHA10_RELEASE_TOKEN=test bash "$publish_script" install.sh 2>&1)
    if echo "$out" | grep -q "SKIP: install.sh: unchanged" && [ "$(upload_count "$state_dir")" -eq 0 ]; then
        pass "skip-unchanged: reported SKIP for identical file, no uploads"
    else
        fail "skip-unchanged: expected SKIP line and 0 uploads, got: $out"
    fi

    kill "$pid" 2>/dev/null
    rm -rf "$state_dir" "$workdir"
}

test_publish_changed() {
    state_dir=$(mktemp -d)
    port=$((20000 + RANDOM % 5000))
    pid=$(start_server normal "$port" "$state_dir")
    wait_for_port "$port" || { fail "publish-changed: server did not start"; kill "$pid" 2>/dev/null; return; }

    workdir=$(mktemp -d)
    cp "$repo_root/scripts/install.sh" "$workdir/install.sh"
    printf '#!/bin/sh\necho old\nmain "$@"\n' > "$state_dir/current_install.sh"
    cp "$repo_root/scripts/install-launcher.sh" "$state_dir/current_install-launcher.sh"

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:$port" MECHA10_RELEASE_TOKEN=test bash "$publish_script" install.sh 2>&1)
    if echo "$out" | grep -q "PASS: install.sh: published and verified" \
        && cmp -s "$workdir/install.sh" "$state_dir/current_install.sh" \
        && [ "$(upload_count "$state_dir")" -eq 1 ]; then
        pass "publish-changed: published, readback matched, exactly 1 upload"
    else
        fail "publish-changed: expected successful single-upload publish, got: $out (uploads=$(upload_count "$state_dir"))"
    fi

    kill "$pid" 2>/dev/null
    rm -rf "$state_dir" "$workdir"
}

test_bad_readback_restored() {
    state_dir=$(mktemp -d)
    port=$((20000 + RANDOM % 5000))
    pid=$(start_server bad-readback-once "$port" "$state_dir")
    wait_for_port "$port" || { fail "bad-readback: server did not start"; kill "$pid" 2>/dev/null; return; }

    workdir=$(mktemp -d)
    cp "$repo_root/scripts/install.sh" "$workdir/install.sh"
    printf '#!/bin/sh\necho old\nmain "$@"\n' > "$state_dir/current_install.sh"
    original_live=$(cat "$state_dir/current_install.sh")
    cp "$repo_root/scripts/install-launcher.sh" "$state_dir/current_install-launcher.sh"

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:$port" MECHA10_RELEASE_TOKEN=test timeout 30 bash "$publish_script" install.sh 2>&1)
    status=$?
    final_live="$(cat "$state_dir/current_install.sh" 2>/dev/null || echo MISSING)"
    if [ "$status" -ne 0 ] \
        && echo "$out" | grep -q "readback never matched" \
        && echo "$out" | grep -q "RESTORED: install.sh: re-uploaded and verified" \
        && [ "$final_live" = "$original_live" ] \
        && [ "$(upload_count "$state_dir")" -eq 2 ]; then
        pass "bad-readback: publish failed loudly, restored original live copy (verified), 2 uploads total"
    else
        fail "bad-readback: expected a loud failure + verified restore to original, got (status=$status, uploads=$(upload_count "$state_dir")): $out"
    fi

    kill "$pid" 2>/dev/null
    rm -rf "$state_dir" "$workdir"
}

test_live_unreachable() {
    workdir=$(mktemp -d)
    cp "$repo_root/scripts/install.sh" "$workdir/install.sh"
    port=$((20000 + RANDOM % 5000))

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:$port" MECHA10_RELEASE_TOKEN=test timeout 10 bash "$publish_script" install.sh 2>&1)
    status=$?
    if [ "$status" -ne 0 ] && echo "$out" | grep -q "could not fetch live copy"; then
        pass "live-unreachable: stopped before uploading anything"
    else
        fail "live-unreachable: expected a loud failure before upload, got (status=$status): $out"
    fi

    rm -rf "$workdir"
}

test_one_of_two_unreachable() {
    state_dir=$(mktemp -d)
    port=$((20000 + RANDOM % 5000))
    pid=$(start_server normal "$port" "$state_dir")
    wait_for_port "$port" || { fail "one-of-two-unreachable: server did not start"; kill "$pid" 2>/dev/null; return; }

    workdir=$(mktemp -d)
    cp "$repo_root/scripts/install.sh" "$workdir/install.sh"
    cp "$repo_root/scripts/install-launcher.sh" "$workdir/install-launcher.sh"
    printf '#!/bin/sh\necho old\nmain "$@"\n' > "$state_dir/current_install.sh"
    # current_install-launcher.sh deliberately not seeded -> 404 on fetch

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:$port" MECHA10_RELEASE_TOKEN=test timeout 20 bash "$publish_script" install.sh install-launcher.sh 2>&1)
    status=$?
    if [ "$status" -ne 0 ] && echo "$out" | grep -q "could not fetch live copy" && [ "$(upload_count "$state_dir")" -eq 0 ]; then
        pass "one-of-two-unreachable: uploaded neither file when the second fetch fails"
    else
        fail "one-of-two-unreachable: expected 0 uploads and a loud failure, got (status=$status, uploads=$(upload_count "$state_dir")): $out"
    fi

    kill "$pid" 2>/dev/null
    rm -rf "$state_dir" "$workdir"
}

test_refuses_bad_live_copy() {
    state_dir=$(mktemp -d)
    port=$((20000 + RANDOM % 5000))
    pid=$(start_server normal "$port" "$state_dir")
    wait_for_port "$port" || { fail "refuses-bad-live-copy: server did not start"; kill "$pid" 2>/dev/null; return; }

    workdir=$(mktemp -d)
    cp "$repo_root/scripts/install.sh" "$workdir/install.sh"
    : > "$state_dir/current_install.sh"
    cp "$repo_root/scripts/install-launcher.sh" "$state_dir/current_install-launcher.sh"

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:$port" MECHA10_RELEASE_TOKEN=test timeout 20 bash "$publish_script" install.sh 2>&1)
    status=$?
    if [ "$status" -ne 0 ] && echo "$out" | grep -q "empty or does not start with" && [ "$(upload_count "$state_dir")" -eq 0 ]; then
        pass "refuses-bad-live-copy: refused an empty live copy, uploaded nothing"
    else
        fail "refuses-bad-live-copy: expected refusal and 0 uploads, got (status=$status, uploads=$(upload_count "$state_dir")): $out"
    fi

    kill "$pid" 2>/dev/null
    rm -rf "$state_dir" "$workdir"
}

test_missing_token() {
    workdir=$(mktemp -d)
    cp "$repo_root/scripts/install.sh" "$workdir/install.sh"

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:1" MECHA10_RELEASE_TOKEN='' timeout 10 bash "$publish_script" install.sh 2>&1)
    status=$?
    if [ "$status" -ne 0 ] && echo "$out" | grep -q "MECHA10_RELEASE_TOKEN is not set"; then
        pass "missing-token: checked before any network call (unreachable API_BASE never mattered)"
    else
        fail "missing-token: expected token check to fail first, got (status=$status): $out"
    fi

    rm -rf "$workdir"
}

# Each test case increments PASS/FAIL via pass()/fail(), but they run as
# background subshells (to stay well under a minute total) — a subshell's
# variable changes don't propagate to this parent shell, so each test's
# stdout is captured to its own file and the parent re-derives PASS/FAIL by
# counting "PASS: "/"FAIL: " lines across all of them after they finish.
results=$(mktemp -d)
test_skip_unchanged        > "$results/1.out" 2>&1 &
test_publish_changed       > "$results/2.out" 2>&1 &
test_bad_readback_restored > "$results/3.out" 2>&1 &
test_live_unreachable      > "$results/4.out" 2>&1 &
test_one_of_two_unreachable > "$results/5.out" 2>&1 &
test_refuses_bad_live_copy > "$results/6.out" 2>&1 &
test_missing_token         > "$results/7.out" 2>&1 &
wait

cat "$results"/*.out
PASS=$(grep -h -c '^PASS: ' "$results"/*.out | awk '{s+=$1} END {print s+0}')
FAIL=$(grep -h -c '^FAIL: ' "$results"/*.out | awk '{s+=$1} END {print s+0}')
rm -rf "$results"

echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
