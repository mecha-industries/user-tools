#!/usr/bin/env bash
# Usage: scripts/ci/check-installers.sh [installer ...]
#
# Pre-publish gate for the public installers (scripts/install.sh,
# scripts/install-launcher.sh). Also run on every PR. For each installer,
# checks:
#   - file is non-empty
#   - first line is exactly "#!/bin/sh"
#   - "sh -n" accepts it
#   - it sources no other file (must be fully self-contained for `curl | sh`)
#   - the last non-blank line is exactly 'main "$@"'
#   - piped into sh, dash and bash against a local fake API server, the
#     stub binary it serves lands in the install directory
#   - a copy of the file truncated at several offsets installs nothing
#
# Needs no network access: the fake API server only listens on 127.0.0.1.
#
# Prints the reason for every failure, distinguishes "could not check" from
# "check failed", and ends with a line of the form "RESULT: n passed, m failed".

set -uo pipefail

PASS=0
FAIL=0

pass() {
    PASS=$((PASS + 1))
    printf 'PASS: %s\n' "$1"
}

fail() {
    FAIL=$((FAIL + 1))
    printf 'FAIL: %s\n' "$1"
}

skip() {
    printf 'SKIP (could not check): %s\n' "$1"
}

check_static() {
    file="$1"

    if [ ! -s "$file" ]; then
        fail "$file: file is empty or missing"
        return
    fi
    pass "$file: non-empty"

    first_line="$(head -n1 "$file")"
    if [ "$first_line" = "#!/bin/sh" ]; then
        pass "$file: first line is '#!/bin/sh'"
    else
        fail "$file: first line is '$first_line', expected '#!/bin/sh'"
    fi

    if sh -n "$file" 2>/tmp/check-installers.syn.$$; then
        pass "$file: sh -n accepts it"
    else
        fail "$file: sh -n rejected it: $(cat /tmp/check-installers.syn.$$)"
    fi
    rm -f /tmp/check-installers.syn.$$

    if grep -Eq '(^|[^#[:alnum:]_])(\.|source)[[:space:]]+("?\$(script_dir|SCRIPT_DIR)|[./])' "$file" \
        || grep -q 'install-common' "$file"; then
        fail "$file: appears to source another file — installers must be self-contained"
    else
        pass "$file: sources no other file"
    fi

    last_line="$(grep -v '^[[:space:]]*$' "$file" | tail -n1)"
    if [ "$last_line" = 'main "$@"' ]; then
        pass "$file: last non-blank line is 'main \"\$@\"'"
    else
        fail "$file: last non-blank line is '$last_line', expected 'main \"\$@\"'"
    fi
}

start_fake_api() {
    port="$1"
    workdir="$2"
    binary_name="$3"

    archive_dir="$workdir/archive"
    mkdir -p "$archive_dir"
    cat > "$archive_dir/$binary_name" <<'EOF'
#!/bin/sh
case "$1" in
    --version) echo "9.9.9" ;;
    --help) echo "stub help" ;;
    *) echo "stub binary" ;;
esac
EOF
    chmod +x "$archive_dir/$binary_name"
    (cd "$archive_dir" && tar -czf "$workdir/archive.tar.gz" "$binary_name")

    python3 - "$port" "$workdir/archive.tar.gz" > "$workdir/server.log" 2>&1 &
    server_py=$!
    cat <<PYEOF > "$workdir/server.py"
import http.server
import sys

PORT = int(sys.argv[1])
ARCHIVE = sys.argv[2]

class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def do_GET(self):
        if self.path.startswith("/api/downloads/"):
            with open(ARCHIVE, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/gzip")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass

http.server.HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
PYEOF
    kill "$server_py" >/dev/null 2>&1 || true
    python3 "$workdir/server.py" "$port" "$workdir/archive.tar.gz" > "$workdir/server.log" 2>&1 &
    echo $!
}

wait_for_port() {
    port="$1"
    tries=0
    while [ "$tries" -lt 50 ]; do
        if command -v curl >/dev/null 2>&1 && curl -sf "http://127.0.0.1:$port/" >/dev/null 2>&1; then
            return 0
        fi
        if command -v curl >/dev/null 2>&1; then
            : # 404 on / is still "server is up"; curl -sf treats 404 as failure, so also accept connection refused vs reset
        fi
        (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null && exec 3<&- 3>&- && return 0
        tries=$((tries + 1))
        sleep 0.1
    done
    return 1
}

run_install() {
    shell="$1"
    file="$2"
    binary_name="$3"
    port="$4"

    if ! command -v "$shell" >/dev/null 2>&1; then
        skip "$file via $shell: $shell not installed on this runner"
        return
    fi

    workdir=$(mktemp -d)
    home_dir="$workdir/home"
    install_dir="$workdir/home/.local/bin"
    mkdir -p "$home_dir"

    (
        HOME="$home_dir"
        export HOME
        MECHA10_API_URL="http://127.0.0.1:$port/api"
        export MECHA10_API_URL
        MECHA10_INSTALL_DIR="$install_dir"
        export MECHA10_INSTALL_DIR
        MECHA10_NO_SERVICE=1
        export MECHA10_NO_SERVICE
        "$shell" "$file" >"$workdir/run.log" 2>&1
    )
    status=$?

    if [ "$status" -eq 0 ] && [ -x "$install_dir/$binary_name" ]; then
        pass "$file via $shell: installed $binary_name to install dir"
    else
        fail "$file via $shell: did not install $binary_name (exit $status); log: $(tail -n 20 "$workdir/run.log" | tr '\n' ' ')"
    fi

    rm -rf "$workdir"
}

run_truncation_checks() {
    shell="$1"
    file="$2"
    binary_name="$3"
    port="$4"

    if ! command -v "$shell" >/dev/null 2>&1; then
        skip "$file truncation via $shell: $shell not installed on this runner"
        return
    fi

    total_lines=$(wc -l < "$file")
    for pct in 10 40 70 95; do
        cut_line=$(( (total_lines * pct) / 100 ))
        [ "$cut_line" -lt 1 ] && cut_line=1

        workdir=$(mktemp -d)
        home_dir="$workdir/home"
        install_dir="$workdir/home/.local/bin"
        mkdir -p "$home_dir"
        truncated="$workdir/truncated.sh"
        head -n "$cut_line" "$file" > "$truncated"

        (
            HOME="$home_dir"
            export HOME
            MECHA10_API_URL="http://127.0.0.1:$port/api"
            export MECHA10_API_URL
            MECHA10_INSTALL_DIR="$install_dir"
            export MECHA10_INSTALL_DIR
            MECHA10_NO_SERVICE=1
            export MECHA10_NO_SERVICE
            "$shell" "$truncated" >"$workdir/run.log" 2>&1
        )

        if [ -x "$install_dir/$binary_name" ]; then
            fail "$file truncated at line $cut_line/$total_lines via $shell: binary was still installed"
        else
            pass "$file truncated at line $cut_line/$total_lines via $shell: nothing installed"
        fi

        rm -rf "$workdir"
    done
}

main() {
    repo_root="$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)"
    cd "$repo_root" || { fail "could not cd to repo root"; echo "RESULT: $PASS passed, $FAIL failed"; exit 1; }

    if [ "$#" -gt 0 ]; then
        files="$*"
    else
        files="scripts/install.sh scripts/install-launcher.sh"
    fi

    for file in $files; do
        check_static "$file"
    done

    if ! command -v python3 >/dev/null 2>&1; then
        skip "functional install checks: python3 not available for fake API server"
    else
        for file in $files; do
            case "$file" in
                *install-launcher.sh) binary_name="mecha10-launcher" ;;
                *) binary_name="mecha10" ;;
            esac

            port=$(( (RANDOM % 5000) + 20000 ))
            workdir=$(mktemp -d)
            server_pid=$(start_fake_api "$port" "$workdir" "$binary_name")

            if wait_for_port "$port"; then
                for shell in sh dash bash; do
                    run_install "$shell" "$file" "$binary_name" "$port"
                done
                for shell in sh dash bash; do
                    run_truncation_checks "$shell" "$file" "$binary_name" "$port"
                done
            else
                fail "$file: fake API server on port $port did not come up"
            fi

            kill "$server_pid" >/dev/null 2>&1 || true
            rm -rf "$workdir"
        done
    fi

    echo "RESULT: $PASS passed, $FAIL failed"
    [ "$FAIL" -eq 0 ]
}

main "$@"
