#!/usr/bin/env bash
# Usage: scripts/ci/check-installers.sh [installer ...]
#
# Pre-publish gate for the public installers (scripts/install.sh,
# scripts/install-launcher.sh). Also run on every PR. For each installer,
# checks:
#   - file is non-empty
#   - first line is exactly "#!/bin/sh"
#   - "sh -n" accepts it
#   - it sources no other file (must be fully self-contained for `curl | sh`),
#     except install-launcher.sh's single, deliberate `. "$ENV_FILE"` line
#   - the last non-blank line is exactly 'main "$@"'
#   - fed into sh, dash and bash via stdin (the way `curl | sh` actually
#     invokes it) against a local fake API server, the stub binary it serves
#     lands in the install directory
#   - a copy of the file truncated at many byte offsets (including inside the
#     main() function body and just before the final 'main "$@"' call)
#     installs nothing and downloads nothing
#
# Needs no network access: the fake API server only listens on 127.0.0.1 and
# picks its own free port.
#
# Prints the reason for every failure, distinguishes "could not check" (a
# required tool is missing on this runner) from "check failed", and ends with
# a line of the form "RESULT: n passed, m failed, k could not check". A
# could-not-check condition is NOT a pass: this gate stands in front of a
# production publish, so exit is non-zero whenever k > 0, even if n failed
# is 0.

set -uo pipefail

PASS=0
FAIL=0
SKIPPED=0

pass() {
    PASS=$((PASS + 1))
    printf 'PASS: %s\n' "$1"
}

fail() {
    FAIL=$((FAIL + 1))
    printf 'FAIL: %s\n' "$1"
}

skip() {
    SKIPPED=$((SKIPPED + 1))
    printf 'SKIP (could not check): %s\n' "$1"
}

# The only line a current installer is allowed to source. Broadened below to
# also catch `. file`, `. "$VAR/path"` (any var name, not just
# script_dir/SCRIPT_DIR) and `source file` forms.
# shellcheck disable=SC2016 # literal text to match against, not an expansion
ALLOWED_SOURCE_LINE='. "$ENV_FILE"'

check_sources_other_file() {
    local file="$1"
    local matched trimmed bad_lines

    bad_lines=""
    while IFS= read -r matched; do
        [ -z "$matched" ] && continue
        trimmed="$(printf '%s' "$matched" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
        if [ "$trimmed" = "$ALLOWED_SOURCE_LINE" ]; then
            continue
        fi
        bad_lines="${bad_lines}${bad_lines:+; }$trimmed"
    done < <(grep -v '^[[:space:]]*#' "$file" | grep -E '(^[[:space:]]*|[;&|][[:space:]]*)(\.|source)[[:space:]]+[^[:space:]]' || true)

    if [ -n "$bad_lines" ]; then
        fail "$file: appears to source another file — installers must be self-contained: $bad_lines"
        return 1
    fi
    return 0
}

check_static() {
    local file="$1"
    local first_line last_line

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

    if check_sources_other_file "$file"; then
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
    local workdir="$1"
    local binary_name="$2"
    local archive_dir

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

    cat <<'PYEOF' > "$workdir/server.py"
import http.server
import sys

ARCHIVE = sys.argv[1]
PORT_FILE = sys.argv[2]
DOWNLOAD_LOG = sys.argv[3]

class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def do_GET(self):
        if self.path.startswith("/api/downloads/"):
            with open(DOWNLOAD_LOG, "a") as log:
                log.write(self.path + "\n")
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

server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
with open(PORT_FILE, "w") as f:
    f.write(str(server.server_address[1]))
server.serve_forever()
PYEOF
    : > "$workdir/downloads.log"
    python3 "$workdir/server.py" "$workdir/archive.tar.gz" "$workdir/port" "$workdir/downloads.log" \
        > "$workdir/server.log" 2>&1 &
    echo $!
}

wait_for_fake_api_port() {
    local workdir="$1"
    local tries=0
    while [ "$tries" -lt 50 ]; do
        if [ -s "$workdir/port" ]; then
            cat "$workdir/port"
            return 0
        fi
        tries=$((tries + 1))
        sleep 0.1
    done
    return 1
}

run_install() {
    local shell="$1"
    local file="$2"
    local binary_name="$3"
    local port="$4"
    local workdir home_dir install_dir status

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
        "$shell" < "$file" >"$workdir/run.log" 2>&1
    )
    status=$?

    if [ "$status" -eq 0 ] && [ -x "$install_dir/$binary_name" ]; then
        pass "$file via $shell (stdin): installed $binary_name to install dir"
    else
        fail "$file via $shell (stdin): did not install $binary_name (exit $status); log: $(tail -n 20 "$workdir/run.log" | tr '\n' ' ')"
    fi

    rm -rf "$workdir"
}

truncation_offsets() {
    local file="$1"
    local total_bytes main_def_offset main_call_offset offsets pct inside_main

    total_bytes=$(wc -c < "$file")
    main_def_offset="$(grep -abo '^main() {' "$file" | head -n1 | cut -d: -f1 || true)"
    main_call_offset="$(grep -abo 'main "\$@"' "$file" | tail -n1 | cut -d: -f1 || true)"

    offsets="1"
    for pct in 10 25 40 60 75 90 95; do
        offsets="$offsets $(((total_bytes * pct) / 100))"
    done

    if [ -n "$main_def_offset" ] && [ -n "$main_call_offset" ] && [ "$main_call_offset" -gt "$main_def_offset" ]; then
        inside_main=$((main_def_offset + ((main_call_offset - main_def_offset) / 2)))
        offsets="$offsets $inside_main"
    fi
    if [ -n "$main_call_offset" ] && [ "$main_call_offset" -gt 0 ]; then
        offsets="$offsets $((main_call_offset - 1))"
    fi

    printf '%s\n' "$offsets"
}

run_truncation_checks() {
    local shell="$1"
    local file="$2"
    local binary_name="$3"
    local port="$4"
    local server_workdir="$5"
    local total_bytes off workdir home_dir install_dir truncated downloads_before downloads_after

    if ! command -v "$shell" >/dev/null 2>&1; then
        skip "$file truncation via $shell: $shell not installed on this runner"
        return
    fi

    total_bytes=$(wc -c < "$file")

    for off in $(truncation_offsets "$file"); do
        [ "$off" -lt 1 ] && off=1
        [ "$off" -gt "$total_bytes" ] && off="$total_bytes"

        workdir=$(mktemp -d)
        home_dir="$workdir/home"
        install_dir="$workdir/home/.local/bin"
        mkdir -p "$home_dir"
        truncated="$workdir/truncated.sh"
        head -c "$off" "$file" > "$truncated"

        downloads_before=$(wc -l < "$server_workdir/downloads.log" 2>/dev/null || echo 0)

        (
            HOME="$home_dir"
            export HOME
            MECHA10_API_URL="http://127.0.0.1:$port/api"
            export MECHA10_API_URL
            MECHA10_INSTALL_DIR="$install_dir"
            export MECHA10_INSTALL_DIR
            MECHA10_NO_SERVICE=1
            export MECHA10_NO_SERVICE
            "$shell" < "$truncated" >"$workdir/run.log" 2>&1
        )

        downloads_after=$(wc -l < "$server_workdir/downloads.log" 2>/dev/null || echo 0)

        if [ -x "$install_dir/$binary_name" ] || [ "$downloads_after" -gt "$downloads_before" ]; then
            fail "$file truncated at byte $off/$total_bytes via $shell: downloaded or installed something it should not have"
        else
            pass "$file truncated at byte $off/$total_bytes via $shell: nothing downloaded or installed"
        fi

        rm -rf "$workdir"
    done
}

main() {
    repo_root="$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)"
    cd "$repo_root" || { fail "could not cd to repo root"; echo "RESULT: $PASS passed, $FAIL failed, $SKIPPED could not check"; exit 1; }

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

            workdir=$(mktemp -d)
            server_pid=$(start_fake_api "$workdir" "$binary_name")

            if port=$(wait_for_fake_api_port "$workdir"); then
                for shell in sh dash bash; do
                    run_install "$shell" "$file" "$binary_name" "$port"
                done
                for shell in sh dash bash; do
                    run_truncation_checks "$shell" "$file" "$binary_name" "$port" "$workdir"
                done
            else
                fail "$file: fake API server did not come up"
            fi

            kill "$server_pid" >/dev/null 2>&1 || true
            rm -rf "$workdir"
        done
    fi

    echo "RESULT: $PASS passed, $FAIL failed, $SKIPPED could not check"
    [ "$FAIL" -eq 0 ] && [ "$SKIPPED" -eq 0 ]
}

main "$@"
