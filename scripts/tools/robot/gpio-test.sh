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
# Picks the GPIO chip by label (pinctrl-bcm2711 on a Pi 4, pinctrl-rp1 on a Pi 5,
# including newer kernels that expose it as gpiochip0) rather than a hardcoded chip
# number, resets each pin to the test's own idle level (not always 0 - e.g. HIGH for
# an active-low board like Viam), and only ever stops the gpioset process it started
# itself.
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

Works with libgpiod v1 and v2, auto-detecting the CLI syntax. Picks the GPIO chip
by label (pinctrl-bcm2711 on a Pi 4, pinctrl-rp1 on a Pi 5) rather than a hardcoded
chip number, resets to the test's own idle level (not always 0), and only ever
stops the gpioset process it started itself.

  --board viam|l298n   Test only the pins that board uses
  --pins N,N            Test an explicit comma-separated list of pin offsets
  --all                 Test every pin in the default candidate set
  --yes                 Skip the safety confirmation prompt
  -h, --help             Show this help
EOF
}

ALL_PINS="4 5 6 11 12 13 15 16 17 18 19 20 21 22 23 24 25 26 27"

# label|pin=role,pin=role,... - role is "active" or "idle" relative to the board's polarity
VIAM_STEPS="left fwd|19=active
left back|13=active
right fwd|6=active
right back|5=active"
VIAM_PINS="5 6 13 19"

L298N_STEPS="motor A forward|18=active,17=active,27=idle
motor A reverse|18=active,17=idle,27=active
motor B forward|12=active,22=active,23=idle
motor B reverse|12=active,22=idle,23=active"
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
STEPS=""
case "$BOARD" in
    viam)
        TEST_PINS="$VIAM_PINS"
        STEPS="$VIAM_STEPS"
        ACTIVE_LOW=1
        ;;
    l298n)
        TEST_PINS="$L298N_PINS"
        STEPS="$L298N_STEPS"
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

PROBE_PIN="$(echo "$TEST_PINS" | awk '{print $1}')"
if [ "$LIBGPIOD_MAJOR" -ge 2 ]; then
    PROBE_OK=1
    gpioget -c "$CHIPNAME" "$PROBE_PIN" >/dev/null 2>&1 || PROBE_OK=0
else
    PROBE_OK=1
    gpioget "$CHIPNAME" "$PROBE_PIN" >/dev/null 2>&1 || PROBE_OK=0
fi
if [ "$PROBE_OK" -ne 1 ]; then
    echo "error: cannot access $CHIPNAME - check permissions (sudo usermod -aG gpio \$USER, then re-login) or wiring" >&2
    exit 1
fi
echo "GPIO access verified"
echo ""

SETTER_PID=""
SETTER_ERR="$(mktemp)"

stop_setter() {
    if [ -n "$SETTER_PID" ] && kill -0 "$SETTER_PID" 2>/dev/null; then
        kill "$SETTER_PID" 2>/dev/null
        wait "$SETTER_PID" 2>/dev/null
    fi
    SETTER_PID=""
}

STOPPING=0

cleanup() {
    STOPPING=1
    stop_setter
    rm -f "$SETTER_ERR"
    echo ""
    echo "Pins released."
}
trap cleanup EXIT

stop_signal() {
    if [ "$STOPPING" -eq 1 ]; then
        return
    fi
    STOPPING=1
    exit "$1"
}
trap 'stop_signal 130' INT
trap 'stop_signal 143' TERM
trap 'stop_signal 129' HUP

set_pins() {
    stop_setter
    : > "$SETTER_ERR"
    if [ "$LIBGPIOD_MAJOR" -ge 2 ]; then
        gpioset -c "$CHIPNAME" "$@" >"$SETTER_ERR" 2>&1 &
    else
        gpioset --mode=signal "$CHIPNAME" "$@" >"$SETTER_ERR" 2>&1 &
    fi
    SETTER_PID=$!
    sleep 0.3
    if ! kill -0 "$SETTER_PID" 2>/dev/null; then
        wait "$SETTER_PID" 2>/dev/null
        RC=$?
        echo "error: gpioset exited immediately (rc=$RC) - pins were NOT driven" >&2
        cat "$SETTER_ERR" >&2
        SETTER_PID=""
        exit 1
    fi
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

if [ -n "$STEPS" ]; then
    while IFS= read -r step; do
        [ -n "$step" ] || continue
        LABEL="${step%%|*}"
        ROLES="${step#*|}"
        echo "========================================"
        echo "TEST: $LABEL"
        echo "========================================"
        pairs=()
        for p in $TEST_PINS; do
            ROLE="idle"
            for r in $(echo "$ROLES" | tr ',' ' '); do
                rp="${r%%=*}"
                rv="${r#*=}"
                if [ "$rp" = "$p" ]; then
                    ROLE="$rv"
                fi
            done
            if [ "$ROLE" = "active" ]; then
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
    done <<EOF
$STEPS
EOF
else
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
fi

echo "=== TESTS COMPLETE ==="
