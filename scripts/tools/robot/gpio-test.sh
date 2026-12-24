#!/bin/bash
# GPIO Motor Pin Test
#
# Hardware debugging utility for testing GPIO pins used for motor control.
# Run manually on a robot's Raspberry Pi - not part of the CLI/launcher
# distribution pipeline the other scripts in this directory serve.
#
# Drives pin(s) HIGH/LOW in sequence and reports what was driven, so you can watch
# the robot's motors/LEDs react and confirm your wiring/board config.
#
# Works with libgpiod v1 (Bookworm's default, 1.6.x) and v2 - the CLI syntax differs
# between major versions and is auto-detected from `gpiodetect --version`.
#
# Supported boards (--board):
#   viam   - Viam Rover 2 style driver, active-low, pins 5/6/13/19
#   l298n  - L298N driver, active-high, pins 12/17/18/22/23/27
#
# Usage:
#   gpio-test.sh --board viam
#   gpio-test.sh --board l298n
#   gpio-test.sh --pins 17,27
#   gpio-test.sh --all
#   gpio-test.sh --board viam --yes

set -u

usage() {
    cat <<'EOF'
Usage: gpio-test.sh (--board viam|l298n | --pins N,N,... | --all) [--yes]

Drives the selected GPIO pin(s) HIGH then LOW, one at a time, so you can confirm
wiring against a motor driver board. Lifts the wheels off the ground first - this
will spin motors.

  --board viam|l298n   Test only the pins that board uses
  --pins N,N            Test an explicit comma-separated list of pin offsets
  --all                 Test every pin in the default candidate set
  --yes                 Skip the safety confirmation prompt
  -h, --help             Show this help
EOF
}

ALL_PINS="4 5 6 11 12 13 15 16 17 18 19 20 21 22 23 24 25 26 27"
VIAM_PINS="5 6 13 19"
L298N_PINS="12 17 18 22 23 27"

BOARD=""
PIN_ARG=""
DO_ALL=0
ASSUME_YES=0

while [ $# -gt 0 ]; do
    case "$1" in
        --board)
            BOARD="$2"
            shift 2
            ;;
        --pins)
            PIN_ARG="$2"
            shift 2
            ;;
        --all)
            DO_ALL=1
            shift
            ;;
        --yes)
            ASSUME_YES=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown argument: $1" >&2
            usage >&2
            exit 1
            ;;
    esac
done

if ! command -v gpiodetect >/dev/null 2>&1; then
    echo "error: gpiodetect not found - install libgpiod tools: sudo apt install gpiod" >&2
    exit 1
fi

ACTIVE_LOW=0
case "$BOARD" in
    viam)
        TEST_PINS="$VIAM_PINS"
        ACTIVE_LOW=1
        ;;
    l298n)
        TEST_PINS="$L298N_PINS"
        ;;
    "")
        if [ -n "$PIN_ARG" ]; then
            TEST_PINS="$(echo "$PIN_ARG" | tr ',' ' ')"
        elif [ "$DO_ALL" -eq 1 ]; then
            TEST_PINS="$ALL_PINS"
        else
            echo "error: no pin selection given - pass --board viam|l298n, --pins N,N or --all" >&2
            usage >&2
            exit 1
        fi
        ;;
    *)
        echo "error: unknown board '$BOARD' - expected viam or l298n" >&2
        exit 1
        ;;
esac

if [ "$ASSUME_YES" -ne 1 ]; then
    echo "WARNING: this drives real motor pins. Lift the robot's wheels off the ground first."
    printf "Continue? [y/N] "
    read -r REPLY
    case "$REPLY" in
        y|Y|yes|YES) ;;
        *)
            echo "Aborted."
            exit 1
            ;;
    esac
fi

echo "=== GPIO Chip Detection ==="
GPIODETECT_OUT="$(gpiodetect 2>&1)"
echo "$GPIODETECT_OUT"
echo ""

CHIPNAME="$(echo "$GPIODETECT_OUT" | grep -E "pinctrl-bcm2711|pinctrl-rp1" | head -n1 | cut -d: -f1)"
if [ -z "$CHIPNAME" ]; then
    CHIPNAME="$(echo "$GPIODETECT_OUT" | head -n1 | cut -d: -f1)"
fi
if [ -z "$CHIPNAME" ]; then
    echo "error: could not determine a GPIO chip - is this a Raspberry Pi?" >&2
    exit 1
fi
echo "Using GPIO chip: $CHIPNAME"

LIBGPIOD_VERSION_STR="$(gpiodetect --version 2>&1 | head -n1)"
LIBGPIOD_MAJOR="$(echo "$LIBGPIOD_VERSION_STR" | grep -oE 'v?[0-9]+\.[0-9]+' | head -n1 | grep -oE '^v?[0-9]+' | tr -d 'v')"
if [ -z "$LIBGPIOD_MAJOR" ]; then
    echo "error: could not parse libgpiod version from '$LIBGPIOD_VERSION_STR' - cannot pick the right CLI syntax" >&2
    exit 1
fi
echo "Detected libgpiod major version: $LIBGPIOD_MAJOR"
echo ""

if ! gpioget "$CHIPNAME" "$(echo "$TEST_PINS" | awk '{print $1}')" >/dev/null 2>&1; then
    echo "error: cannot access $CHIPNAME - check permissions (sudo usermod -aG gpio \$USER, then re-login) or wiring" >&2
    exit 1
fi
echo "GPIO access verified"
echo ""

SETTER_PID=""

stop_setter() {
    if [ -n "$SETTER_PID" ] && kill -0 "$SETTER_PID" 2>/dev/null; then
        kill "$SETTER_PID" 2>/dev/null
        wait "$SETTER_PID" 2>/dev/null
    fi
    SETTER_PID=""
}

cleanup() {
    stop_setter
    echo ""
    echo "Pins released."
}
trap cleanup EXIT INT TERM

set_pins() {
    stop_setter
    if [ "$LIBGPIOD_MAJOR" -ge 2 ]; then
        gpioset -c "$CHIPNAME" "$@" &
    else
        gpioset --mode=signal "$CHIPNAME" "$@" &
    fi
    SETTER_PID=$!
    sleep 0.3
}

idle_value() {
    if [ "$ACTIVE_LOW" -eq 1 ]; then
        echo 1
    else
        echo 0
    fi
}

active_value() {
    if [ "$ACTIVE_LOW" -eq 1 ]; then
        echo 0
    else
        echo 1
    fi
}

IDLE="$(idle_value)"
ACTIVE="$(active_value)"

baseline_pairs() {
    local pairs=()
    for pin in $TEST_PINS; do
        pairs+=("$pin=$IDLE")
    done
    printf '%s\n' "${pairs[@]}"
}

echo "=== GPIO Motor Pin Test ==="
echo "Chip: $CHIPNAME   Pins: $TEST_PINS   Idle level: $IDLE   Active level: $ACTIVE"
echo ""

echo ">>> Baseline (idle) <<<"
mapfile -t baseline < <(baseline_pairs)
set_pins "${baseline[@]}"
sleep 1

for pin in $TEST_PINS; do
    echo "========================================"
    echo "TEST: pin $pin -> ACTIVE ($ACTIVE), others idle ($IDLE)"
    echo "========================================"
    pairs=()
    for p in $TEST_PINS; do
        if [ "$p" = "$pin" ]; then
            pairs+=("$p=$ACTIVE")
        else
            pairs+=("$p=$IDLE")
        fi
    done
    set_pins "${pairs[@]}"
    sleep 2

    echo ">>> back to idle <<<"
    mapfile -t baseline < <(baseline_pairs)
    set_pins "${baseline[@]}"
    sleep 0.5
    echo ""
done

echo "=== TESTS COMPLETE ==="
