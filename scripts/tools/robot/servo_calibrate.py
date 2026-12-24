#!/usr/bin/env python3
"""Interactively find safe min/max/centre pulse widths for one hardware-PWM servo.

Uses the same /sys/class/pwm sysfs channel servo_test.py drives. Starts the servo
at 1500us (centre) and lets you step the pulse width up/down to explore the
servo's safe range, refusing to leave 500-2500us. Always disables the PWM channel
on exit, including Ctrl+C.

At the end, prints a JSON snippet with min_us/max_us - the fields mecha10's servo
node `gpio`/`pwm` controller configs actually use - and the centre pulse width
separately (the servo node config has no "centre" field).

Usage:
  servo_calibrate.py --chip 0 --channel 0
"""

import argparse
import sys
import time
from pathlib import Path

PERIOD_NS = 20_000_000
START_US = 1500
MIN_BOUND_US = 500
MAX_BOUND_US = 2500
DEFAULT_STEP_US = 50


class PwmError(Exception):
    pass


class PwmChannel:
    def __init__(self, chip: int, channel: int):
        self.chip = chip
        self.channel = channel
        self.chip_path = Path(f"/sys/class/pwm/pwmchip{chip}")
        self.channel_path = self.chip_path / f"pwm{channel}"
        self.started = False

    def start(self):
        if not self.chip_path.exists():
            existing = sorted(p.name for p in Path("/sys/class/pwm").glob("pwmchip*")) if Path("/sys/class/pwm").exists() else []
            available = ", ".join(existing) if existing else "none"
            raise PwmError(
                f"pwmchip{self.chip} not found (available: {available}). "
                "Enable the overlay with dtoverlay=pwm-2chan in /boot/firmware/config.txt, then reboot."
            )
        try:
            if not self.channel_path.exists():
                (self.chip_path / "export").write_text(str(self.channel))
                for _ in range(50):
                    if self.channel_path.exists():
                        break
                    time.sleep(0.01)
                else:
                    raise PwmError(f"pwm{self.channel} on pwmchip{self.chip} did not appear after export")
            (self.channel_path / "period").write_text(str(PERIOD_NS))
            (self.channel_path / "duty_cycle").write_text("0")
            (self.channel_path / "enable").write_text("1")
            self.started = True
        except PermissionError:
            raise PwmError(
                f"permission denied accessing pwmchip{self.chip}/pwm{self.channel}. "
                "Add your user to the gpio group and re-login: sudo usermod -aG gpio $USER"
            )
        except OSError as e:
            if e.errno == 16:
                raise PwmError(f"pwm{self.channel} on pwmchip{self.chip} is busy - another process already has it exported")
            raise PwmError(f"failed to start pwmchip{self.chip}/pwm{self.channel}: {e}")

    def set_pulse_us(self, pulse_us: int):
        (self.channel_path / "duty_cycle").write_text(str(pulse_us * 1000))

    def stop(self):
        if not self.started:
            return
        try:
            (self.channel_path / "enable").write_text("0")
        except OSError:
            pass
        finally:
            try:
                (self.chip_path / "unexport").write_text(str(self.channel))
            except OSError:
                pass
            self.started = False


def clamp_pulse(pulse_us):
    return max(MIN_BOUND_US, min(MAX_BOUND_US, pulse_us))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--chip", type=int, required=True, help="PWM chip number (e.g. 0)")
    p.add_argument("--channel", type=int, required=True, help="PWM channel number (e.g. 0)")
    p.add_argument("--step", type=int, default=DEFAULT_STEP_US, help=f"pulse-width step in microseconds (default: {DEFAULT_STEP_US})")
    args = p.parse_args()

    if not sys.platform.startswith("linux"):
        print("error: servo_calibrate.py only works on Linux (needs /sys/class/pwm) - run it on the robot's Pi", file=sys.stderr)
        sys.exit(1)

    ch = PwmChannel(args.chip, args.channel)
    try:
        ch.start()
    except PwmError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)

    pulse_us = START_US
    min_seen = pulse_us
    max_seen = pulse_us
    step = args.step

    print(f"Servo on pwmchip{args.chip}/pwm{args.channel}, starting at {pulse_us}us (centre).")
    print(f"Commands: + / - step by {step}us, s N set to N us, q done, Ctrl+C aborts without printing config.")

    try:
        ch.set_pulse_us(pulse_us)
        while True:
            print(f"pulse={pulse_us}us  min_seen={min_seen}  max_seen={max_seen}")
            try:
                cmd = input("> ").strip()
            except EOFError:
                break
            if not cmd:
                continue
            if cmd in ("q", "quit", "done"):
                break
            if cmd in ("+", "up"):
                pulse_us = clamp_pulse(pulse_us + step)
            elif cmd in ("-", "down"):
                pulse_us = clamp_pulse(pulse_us - step)
            elif cmd.startswith("s "):
                try:
                    requested = int(cmd[2:].strip())
                except ValueError:
                    print("error: expected 's <microseconds>'")
                    continue
                clamped = clamp_pulse(requested)
                if clamped != requested:
                    print(f"refused: {requested}us is outside the safe {MIN_BOUND_US}-{MAX_BOUND_US}us range, clamped to {clamped}")
                pulse_us = clamped
            else:
                print("unknown command - use +, -, s N, or q")
                continue
            ch.set_pulse_us(pulse_us)
            min_seen = min(min_seen, pulse_us)
            max_seen = max(max_seen, pulse_us)
    except KeyboardInterrupt:
        print("\nAborted - no config printed.")
        ch.stop()
        sys.exit(1)
    finally:
        ch.stop()

    print("")
    print("mecha10 servo node config snippet (gpio controller min_us/max_us):")
    print("{")
    print(f'  "min_us": {min_seen},')
    print(f'  "max_us": {max_seen}')
    print("}")
    print(f"Centre pulse width observed: {START_US}us (not a servo node config field - the node has no 'centre' option)")


if __name__ == "__main__":
    main()
