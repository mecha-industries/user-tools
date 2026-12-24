#!/bin/sh
# shellcheck shell=sh

main() {
set -eu

TOOLS_REF="${MECHA10_TOOLS_REF:-main}"
BASE_URL="${MECHA10_TOOLS_BASE_URL:-https://raw.githubusercontent.com/mecha-industries/user-tools}"

case "$TOOLS_REF" in
    *[!A-Za-z0-9._/-]*|"")
        echo "Error: MECHA10_TOOLS_REF has invalid characters: '$TOOLS_REF'" >&2
        exit 1
        ;;
esac

print_list() {
    cat <<'LISTEOF'
Usage: run.sh <tool> [args...]
       run.sh list

Available tools (scripts/tools/robot/):
  first-boot        Full first-time provisioning of a fresh Raspberry Pi OS install (run as root)
  robot-info        Read-only system/hardware report, never drives any hardware
  find-port         Find which USB serial port a device just landed on
  find-cameras      List cameras and save a test image from each
  i2c-test          Scan an I2C bus and report detected devices
  imu-test          Read live accelerometer/gyro/temperature data from an MPU6050 IMU
  gpio-test         Cycle GPIO motor-control pins for wiring/driver-board debugging
  servo-test        Sweep a servo through min/mid/max pulse widths over hardware PWM
  servo-calibrate   Interactively find a servo's safe min/max/centre pulse widths
  wifi-update       Update a robot's wifi over SSH or via a first-boot bootfs job (currently
                    sources a shared lib file and will not run standalone until that is inlined)
LISTEOF
}

TOOL_NAME="${1:-list}"
[ $# -gt 0 ] && shift

case "$TOOL_NAME" in
    list)
        print_list
        exit 0
        ;;
esac

NORMALIZED=$(printf '%s' "$TOOL_NAME" | tr '_' '-')
case "$NORMALIZED" in
    *.py) NORMALIZED=${NORMALIZED%.py} ;;
    *.sh) NORMALIZED=${NORMALIZED%.sh} ;;
esac

case "$NORMALIZED" in
    first-boot)       FILE="first-boot.sh";     INTERP="bash" ;;
    robot-info)       FILE="robot_info.py";     INTERP="python3" ;;
    find-port)        FILE="find_port.py";      INTERP="python3" ;;
    find-cameras)     FILE="find_cameras.py";   INTERP="python3" ;;
    i2c-test)         FILE="i2c-test.sh";       INTERP="bash" ;;
    imu-test)         FILE="imu-test.py";       INTERP="python3" ;;
    gpio-test)        FILE="gpio-test.sh";      INTERP="bash" ;;
    servo-test)       FILE="servo_test.py";     INTERP="python3" ;;
    servo-calibrate)  FILE="servo_calibrate.py"; INTERP="python3" ;;
    wifi-update)      FILE="wifi-update.sh";    INTERP="bash" ;;
    *)
        echo "Error: unknown tool '$TOOL_NAME'" >&2
        print_list >&2
        exit 1
        ;;
esac

if ! command -v "$INTERP" >/dev/null 2>&1; then
    echo "Error: $INTERP is required to run this tool but was not found on PATH" >&2
    exit 1
fi

if command -v curl >/dev/null 2>&1; then
    DOWNLOADER="curl"
elif command -v wget >/dev/null 2>&1; then
    DOWNLOADER="wget"
else
    echo "Error: curl or wget is required to download this tool but neither was found on PATH" >&2
    exit 1
fi

TMP_DIR=$(mktemp -d) || { echo "Error: could not create a temporary directory" >&2; exit 1; }

cleanup() {
    rm -rf "$TMP_DIR"
}
trap cleanup EXIT

forward_signal() {
    if [ -n "${TOOL_PID:-}" ]; then
        kill -"$1" "$TOOL_PID" 2>/dev/null || :
    fi
}
trap 'forward_signal INT' INT
trap 'forward_signal TERM' TERM

URL="$BASE_URL/$TOOLS_REF/scripts/tools/robot/$FILE"
DEST="$TMP_DIR/$FILE"

if [ "$DOWNLOADER" = "curl" ]; then
    if ! curl -fsSL -o "$DEST" "$URL"; then
        echo "Error: failed to download $URL" >&2
        exit 1
    fi
else
    if ! wget -q -O "$DEST" "$URL"; then
        echo "Error: failed to download $URL" >&2
        exit 1
    fi
fi

if [ ! -s "$DEST" ]; then
    echo "Error: downloaded file is empty: $URL" >&2
    exit 1
fi

HAVE_TTY=0
if ( : < /dev/tty ) 2>/dev/null; then
    HAVE_TTY=1
fi

if [ "$HAVE_TTY" = 1 ]; then
    "$INTERP" "$DEST" "$@" < /dev/tty &
else
    "$INTERP" "$DEST" "$@" &
fi
TOOL_PID=$!

wait "$TOOL_PID"
EXIT_CODE=$?
exit "$EXIT_CODE"
}

main "$@"
