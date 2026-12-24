#!/usr/bin/env bash
# Usage: scripts/ci/publish-installers.sh [installer ...]
#
# Publishes the given installers (default: scripts/install.sh,
# scripts/install-launcher.sh) to the live API, skipping any file whose
# bytes already match the live copy. Requires MECHA10_RELEASE_TOKEN and,
# optionally, API_BASE (default https://mecha.industries/api) in the
# environment.
#
# For each file:
#   1. fetch the live copy; if that fails, stop before uploading anything
#   2. if the live bytes already match the local file, skip the upload
#   3. otherwise upload, then read back the live copy a few times with
#      retries; if the readback never matches, re-upload the saved live
#      copy from step 1 and fail

set -uo pipefail

: "${API_BASE:=https://mecha.industries/api}"

declare -A UPLOAD_NAME=(
    ["install.sh"]="install-cli.sh"
    ["install-launcher.sh"]="install-launcher-cli.sh"
)
declare -A READBACK_PATH=(
    ["install.sh"]="/install.sh"
    ["install-launcher.sh"]="/install-launcher.sh"
)

upload_file() {
    local_path="$1"
    upload_name="$2"

    if [ -z "${MECHA10_RELEASE_TOKEN:-}" ]; then
        echo "FAIL: MECHA10_RELEASE_TOKEN is not set" >&2
        return 1
    fi

    curl -4 -sf -X POST "${API_BASE}/uploads/install-script/${upload_name}" \
        -H "x-release-token: ${MECHA10_RELEASE_TOKEN}" \
        -F "file=@${local_path}"
}

fetch_readback() {
    readback_path="$1"
    out="$2"
    curl -4 -sf "${API_BASE}${readback_path}" -o "$out"
}

publish_one() {
    local_path="$1"
    key="$(basename "$local_path")"
    upload_name="${UPLOAD_NAME[$key]}"
    readback_path="${READBACK_PATH[$key]}"

    live_copy=$(mktemp)
    if ! fetch_readback "$readback_path" "$live_copy"; then
        echo "FAIL: $local_path: could not fetch live copy at ${API_BASE}${readback_path} — stopping before upload" >&2
        rm -f "$live_copy"
        return 1
    fi

    if cmp -s "$local_path" "$live_copy"; then
        echo "SKIP: $local_path: unchanged, not re-publishing"
        rm -f "$live_copy"
        return 0
    fi

    echo "PUBLISH: $local_path -> uploads/install-script/${upload_name} (read back at ${readback_path})"
    if ! upload_file "$local_path" "$upload_name" >/dev/null; then
        echo "FAIL: $local_path: upload failed" >&2
        rm -f "$live_copy"
        return 1
    fi

    tries=0
    matched=0
    while [ "$tries" -lt 5 ]; do
        tries=$((tries + 1))
        readback=$(mktemp)
        if fetch_readback "$readback_path" "$readback" && cmp -s "$local_path" "$readback"; then
            matched=1
            rm -f "$readback"
            break
        fi
        rm -f "$readback"
        sleep 2
    done

    if [ "$matched" -eq 1 ]; then
        echo "PASS: $local_path: published and verified by readback"
        rm -f "$live_copy"
        return 0
    fi

    echo "FAIL: $local_path: readback never matched after upload — restoring previous live copy" >&2
    if upload_file "$live_copy" "$upload_name" >/dev/null; then
        echo "RESTORED: $local_path: re-uploaded the previous live copy" >&2
    else
        echo "FAIL: $local_path: could not restore the previous live copy either — manual intervention needed" >&2
    fi
    rm -f "$live_copy"
    return 1
}

main() {
    if [ "$#" -gt 0 ]; then
        files=("$@")
    else
        files=("scripts/install.sh" "scripts/install-launcher.sh")
    fi

    status=0
    for f in "${files[@]}"; do
        key="$(basename "$f")"
        if [ -z "${UPLOAD_NAME[$key]+x}" ]; then
            echo "FAIL: $f: no upload mapping configured" >&2
            status=1
            continue
        fi
        publish_one "$f" || status=1
    done

    exit "$status"
}

main "$@"
