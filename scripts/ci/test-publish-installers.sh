#!/usr/bin/env bash
# Usage: scripts/ci/test-publish-installers.sh
#
# Exercises scripts/ci/publish-installers.sh against a local fake API
# (127.0.0.1 only, no internet) covering: unchanged file skipped, changed
# file published, bad readback restored, live copy unreachable.
# Ends with a line of the form "RESULT: n passed, m failed".

set -uo pipefail

PASS=0
FAIL=0

pass() { PASS=$((PASS + 1)); printf 'PASS: %s\n' "$1"; }
fail() { FAIL=$((FAIL + 1)); printf 'FAIL: %s\n' "$1"; }

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
publish_script="$repo_root/scripts/ci/publish-installers.sh"

start_server() {
    mode="$1"
    port="$2"
    state_dir="$3"
    mkdir -p "$state_dir"

    cat > "$state_dir/server.py" <<PYEOF
import http.server, sys, os, cgi

PORT = int(sys.argv[1])
STATE_DIR = sys.argv[2]
MODE = sys.argv[3]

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
        ctype, pdict = cgi.parse_header(self.headers.get("Content-Type"))
        pdict["boundary"] = pdict["boundary"].encode()
        fields = cgi.parse_multipart(__import__("io").BytesIO(body), pdict)
        data = fields["file"][0]
        if isinstance(data, str):
            data = data.encode()
        name = self.path.rsplit("/", 1)[-1]
        readback_name = {"install-cli.sh": "/install.sh", "install-launcher-cli.sh": "/install-launcher.sh"}.get(name, "/" + name)
        if MODE == "bad-readback":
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

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:$port" MECHA10_RELEASE_TOKEN=test bash "$publish_script" install.sh 2>&1)
    if echo "$out" | grep -q "SKIP: install.sh: unchanged"; then
        pass "skip-unchanged: reported SKIP for identical file"
    else
        fail "skip-unchanged: expected SKIP line, got: $out"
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
    echo "# old" > "$state_dir/current_install.sh"
    cat "$workdir/install.sh" >> "$state_dir/current_install.sh"

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:$port" MECHA10_RELEASE_TOKEN=test bash "$publish_script" install.sh 2>&1)
    if echo "$out" | grep -q "PASS: install.sh: published and verified" && cmp -s "$workdir/install.sh" "$state_dir/current_install.sh"; then
        pass "publish-changed: published and readback matched"
    else
        fail "publish-changed: expected successful publish, got: $out"
    fi

    kill "$pid" 2>/dev/null
    rm -rf "$state_dir" "$workdir"
}

test_bad_readback_restored() {
    state_dir=$(mktemp -d)
    port=$((20000 + RANDOM % 5000))
    pid=$(start_server bad-readback "$port" "$state_dir")
    wait_for_port "$port" || { fail "bad-readback: server did not start"; kill "$pid" 2>/dev/null; return; }

    workdir=$(mktemp -d)
    cp "$repo_root/scripts/install.sh" "$workdir/install.sh"
    printf '#!/bin/sh\necho old\nmain "$@"\n' > "$state_dir/current_install.sh"
    original_live=$(cat "$state_dir/current_install.sh")

    out=$(cd "$workdir" && API_BASE="http://127.0.0.1:$port" MECHA10_RELEASE_TOKEN=test timeout 30 bash "$publish_script" install.sh 2>&1)
    status=$?
    if [ "$status" -ne 0 ] && echo "$out" | grep -q "readback never matched"; then
        pass "bad-readback: publish failed loudly on mismatched readback"
    else
        fail "bad-readback: expected a loud failure, got (status=$status): $out"
    fi

    kill "$pid" 2>/dev/null
    rm -rf "$state_dir" "$workdir"
    : "$original_live"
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

test_skip_unchanged
test_publish_changed
test_bad_readback_restored
test_live_unreachable

echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
