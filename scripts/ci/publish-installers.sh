#!/usr/bin/env bash
# Usage: scripts/ci/publish-installers.sh [installer ...]
#
# Publishes the given installers (default: scripts/install.sh,
# scripts/install-launcher.sh) to the live API, skipping any file whose
# bytes already match the live copy. Requires MECHA10_RELEASE_TOKEN and,
# optionally, API_BASE (default https://mecha.industries/api) in the
# environment.
#
# Sequence:
#   0. check MECHA10_RELEASE_TOKEN is present before doing anything else
#   1. fetch BOTH live copies first; if either fetch fails, upload nothing
#   2. for each file whose bytes already match the live copy, skip it
#   3. otherwise upload; on upload error OR on readback mismatch, read the
#      live copy back (an "errored" upload may still have been stored) and,
#      if it is neither the old nor the new bytes, restore the old bytes and
#      verify the restore by reading back again
#
# A live copy is only ever saved/restored if it is non-empty and starts with
# "#!/bin/sh" — anything else is treated as an unreadable/corrupt fetch.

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

is_valid_live_copy() {
    local path="$1"
    [ -s "$path" ] || return 1
    [ "$(head -n1 "$path")" = "#!/bin/sh" ] || return 1
    return 0
}

upload_file() {
    local local_path="$1"
    local upload_name="$2"

    curl -4 -sf -X POST "${API_BASE}/uploads/install-script/${upload_name}" \
        -H "x-release-token: ${MECHA10_RELEASE_TOKEN}" \
        -F "file=@${local_path}"
}

fetch_readback() {
    local readback_path="$1"
    local out="$2"
    curl -4 -sf "${API_BASE}${readback_path}" -o "$out"
}

restore_live_copy() {
    local local_path="$1"
    local key="$2"
    local upload_name="${UPLOAD_NAME[$key]}"
    local readback_path="${READBACK_PATH[$key]}"
    local saved_old="$3"
    local verify

    if ! is_valid_live_copy "$saved_old"; then
        echo "FAIL: $local_path: refusing to restore — saved old live copy is empty or missing '#!/bin/sh'" >&2
        return 1
    fi

    if ! upload_file "$saved_old" "$upload_name" >/dev/null; then
        echo "FAIL: $local_path: could not restore the previous live copy — upload itself failed; manual intervention needed" >&2
        return 1
    fi

    verify=$(mktemp)
    if fetch_readback "$readback_path" "$verify" && cmp -s "$saved_old" "$verify"; then
        echo "RESTORED: $local_path: re-uploaded and verified the previous live copy" >&2
        rm -f "$verify"
        return 0
    fi

    echo "FAIL: $local_path: restore upload was sent but readback after restore does not match the original — manual intervention needed" >&2
    rm -f "$verify"
    return 1
}

handle_upload_failure() {
    local local_path="$1"
    local key="$2"
    local reason="$3"
    local saved_old="$4"
    local intended_new="$5"
    local upload_name readback_path current

    upload_name="${UPLOAD_NAME[$key]}"
    readback_path="${READBACK_PATH[$key]}"

    echo "FAIL: $local_path: $reason" >&2

    current=$(mktemp)
    if ! fetch_readback "$readback_path" "$current"; then
        echo "FAIL: $local_path: could not read back the live copy after the failed upload to check its state" >&2
        rm -f "$current"
        return 1
    fi

    if cmp -s "$saved_old" "$current"; then
        echo "FAIL: $local_path: live copy is unchanged (still the old content) — nothing to restore" >&2
        rm -f "$current"
        return 1
    fi

    if cmp -s "$intended_new" "$current"; then
        echo "FAIL: $local_path: upload reported failure but the new content is actually live — leaving as-is" >&2
        rm -f "$current"
        return 1
    fi

    echo "FAIL: $local_path: live copy after the failed upload is neither the old nor the new content — restoring" >&2
    rm -f "$current"
    restore_live_copy "$local_path" "$key" "$saved_old"
    return 1
}

publish_one() {
    local local_path="$1"
    local live_copy="$2"
    local key upload_name readback_path tries matched readback
    key="$(basename "$local_path")"
    upload_name="${UPLOAD_NAME[$key]}"
    readback_path="${READBACK_PATH[$key]}"

    if cmp -s "$local_path" "$live_copy"; then
        echo "SKIP: $local_path: unchanged, not re-publishing"
        return 0
    fi

    echo "PUBLISH: $local_path -> uploads/install-script/${upload_name} (read back at ${readback_path})"
    if ! upload_file "$local_path" "$upload_name" >/dev/null; then
        handle_upload_failure "$local_path" "$key" "upload failed" "$live_copy" "$local_path"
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
        return 0
    fi

    handle_upload_failure "$local_path" "$key" "readback never matched after upload" "$live_copy" "$local_path"
    return 1
}

main() {
    if [ -z "${MECHA10_RELEASE_TOKEN:-}" ]; then
        echo "FAIL: MECHA10_RELEASE_TOKEN is not set" >&2
        exit 1
    fi

    if [ "$#" -gt 0 ]; then
        files=("$@")
    else
        files=("scripts/install.sh" "scripts/install-launcher.sh")
    fi

    for f in "${files[@]}"; do
        key="$(basename "$f")"
        if [ -z "${UPLOAD_NAME[$key]+x}" ]; then
            echo "FAIL: $f: no upload mapping configured" >&2
            exit 1
        fi
    done

    declare -A live_copies
    fetch_failed=0
    for f in "${files[@]}"; do
        key="$(basename "$f")"
        readback_path="${READBACK_PATH[$key]}"
        live_copy=$(mktemp)
        if ! fetch_readback "$readback_path" "$live_copy"; then
            echo "FAIL: $f: could not fetch live copy at ${API_BASE}${readback_path} — stopping before uploading anything" >&2
            fetch_failed=1
            rm -f "$live_copy"
            continue
        fi
        if ! is_valid_live_copy "$live_copy"; then
            echo "FAIL: $f: fetched live copy at ${API_BASE}${readback_path} is empty or does not start with '#!/bin/sh' — treating as a corrupt fetch, stopping before uploading anything" >&2
            fetch_failed=1
            rm -f "$live_copy"
            continue
        fi
        live_copies["$key"]="$live_copy"
    done

    if [ "$fetch_failed" -ne 0 ]; then
        for key in "${!live_copies[@]}"; do
            rm -f "${live_copies[$key]}"
        done
        exit 1
    fi

    status=0
    for f in "${files[@]}"; do
        key="$(basename "$f")"
        publish_one "$f" "${live_copies[$key]}" || status=1
    done

    for key in "${!live_copies[@]}"; do
        rm -f "${live_copies[$key]}"
    done

    exit "$status"
}

main "$@"
