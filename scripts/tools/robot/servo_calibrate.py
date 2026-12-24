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
import signal
import sys
import time
from pathlib import Path

PERIOD_NS = 20_000_000

PWM_SYSFS_ROOT = Path("/sys/class/pwm")
START_US = 1500
MIN_BOUND_US = 500
MAX_BOUND_US = 2500
DEFAULT_STEP_US = 50


class PwmError(Exception):
    pass


class Terminated(Exception):
    def __init__(self, exit_code):
        super().__init__(f"terminated, exit code {exit_code}")
        self.exit_code = exit_code


_stopping = False


def enter_stopping():
    global _stopping
    _stopping = True


def install_signal_handlers():
    def _handler(exit_code):
        def handler(signum, frame):
            if _stopping:
                return
            enter_stopping()
            raise Terminated(exit_code)

        return handler

    signal.signal(signal.SIGINT, _handler(130))
    signal.signal(signal.SIGTERM, _handler(143))
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        signal.signal(signal.SIGHUP, _handler(129))


class PwmChannel:
    def __init__(self, chip: int, channel: int):
        self.chip = chip
        self.channel = channel
        self.chip_path = PWM_SYSFS_ROOT / f"pwmchip{chip}"
        self.channel_path = self.chip_path / f"pwm{channel}"
        self.started = False
        self._we_exported = False
        self._we_enabled = False

    def _retry_write(self, path, value):
        last_err = None
        for _ in range(20):
            try:
                path.write_text(value)
                return
            except PermissionError as e:
                last_err = e
                time.sleep(0.05)
        raise last_err

    def start(self):
        if not self.chip_path.exists():
            existing = sorted(p.name for p in PWM_SYSFS_ROOT.glob("pwmchip*")) if PWM_SYSFS_ROOT.exists() else []
            available = ", ".join(existing) if existing else "none"
            raise PwmError(
                f"pwmchip{self.chip} not found (available: {available}). "
                "Enable the overlay with dtoverlay=pwm-2chan in /boot/firmware/config.txt, then reboot."
            )
        try:
            if not self.channel_path.exists():
                (self.chip_path / "export").write_text(str(self.channel))
                self._we_exported = True
                for _ in range(50):
                    if self.channel_path.exists():
                        break
                    time.sleep(0.01)
                else:
                    raise PwmError(f"pwm{self.channel} on pwmchip{self.chip} did not appear after export")
            self._retry_write(self.channel_path / "period", str(PERIOD_NS))
            self._retry_write(self.channel_path / "duty_cycle", "0")
            self._we_enabled = True
            self._retry_write(self.channel_path / "enable", "1")
            self.started = True
        except PermissionError:
            self._undo_partial_start()
            raise PwmError(
                f"permission denied accessing pwmchip{self.chip}/pwm{self.channel}. "
                "Add your user to the gpio group and re-login: sudo usermod -aG gpio $USER"
            )
        except OSError as e:
            self._undo_partial_start()
            if e.errno == 16:
                raise PwmError(f"pwm{self.channel} on pwmchip{self.chip} is busy - another process already has it exported")
            raise PwmError(f"failed to start pwmchip{self.chip}/pwm{self.channel}: {e}")
        except BaseException:
            self._undo_partial_start()
            raise

    def _undo_partial_start(self):
        enter_stopping()
        if self._we_enabled:
            try:
                (self.channel_path / "enable").write_text("0")
            except OSError:
                pass
            self._we_enabled = False
        if self._we_exported:
            try:
                (self.chip_path / "unexport").write_text(str(self.channel))
            except OSError:
                pass
            self._we_exported = False

    def set_pulse_us(self, pulse_us: int):
        (self.channel_path / "duty_cycle").write_text(str(pulse_us * 1000))

    def stop(self):
        enter_stopping()
        if not self.started:
            return
        try:
            (self.channel_path / "enable").write_text("0")
        except OSError:
            pass
        finally:
            if self._we_exported:
                try:
                    (self.chip_path / "unexport").write_text(str(self.channel))
                except OSError:
                    pass
            self.started = False
            self._we_enabled = False


def clamp_pulse(pulse_us):
    return max(MIN_BOUND_US, min(MAX_BOUND_US, pulse_us))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--chip", type=int, required=True, help="PWM chip number (e.g. 0)")
    p.add_argument("--channel", type=int, required=True, help="PWM channel number (e.g. 0)")
    p.add_argument("--step", type=int, default=DEFAULT_STEP_US, help=f"pulse-width step in microseconds (default: {DEFAULT_STEP_US})")
    args = p.parse_args()

    if args.step <= 0:
        print("error: --step must be a positive number of microseconds", file=sys.stderr)
        sys.exit(1)

    if not sys.platform.startswith("linux"):
        print("error: servo_calibrate.py only works on Linux (needs /sys/class/pwm) - run it on the robot's Pi", file=sys.stderr)
        sys.exit(1)

    install_signal_handlers()

    pulse_us = START_US
    min_marked = None
    max_marked = None
    centre_marked = None
    step = args.step

    print(f"Servo on pwmchip{args.chip}/pwm{args.channel}, starting at {pulse_us}us (centre).")
    print(f"Commands: + / - step by {step}us, s N set to N us, min/max/centre mark the current position, q done, Ctrl+C aborts without printing config.")

    ch = PwmChannel(args.chip, args.channel)
    try:
        ch.start()
    except PwmError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    except Terminated as e:
        sys.exit(e.exit_code)
    except KeyboardInterrupt:
        sys.exit(130)

    aborted = False
    exit_code = 0
    try:
        ch.set_pulse_us(pulse_us)
        while True:
            print(f"pulse={pulse_us}us  min_marked={min_marked}  max_marked={max_marked}  centre_marked={centre_marked}")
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
            elif cmd in ("min", "mark min"):
                min_marked = pulse_us
                print(f"marked min = {pulse_us}us")
                continue
            elif cmd in ("max", "mark max"):
                max_marked = pulse_us
                print(f"marked max = {pulse_us}us")
                continue
            elif cmd in ("centre", "center", "mark centre", "mark center"):
                centre_marked = pulse_us
                print(f"marked centre = {pulse_us}us")
                continue
            elif cmd.startswith("s "):
                try:
                    requested = int(cmd[2:].strip())
                except ValueError:
                    print("error: expected 's <microseconds>'")
                    continue
                clamped = clamp_pulse(requested)
                if clamped != requested:
                    print(f"refused: {requested}us is outside the safe {MIN_BOUND_US}-{MAX_BOUND_US}us range - not moving")
                    continue
                pulse_us = clamped
            else:
                print("unknown command - use +, -, s N, min, max, centre, or q")
                continue
            ch.set_pulse_us(pulse_us)
    except KeyboardInterrupt:
        aborted = True
        exit_code = 130
    except Terminated as e:
        aborted = True
        exit_code = e.exit_code
    finally:
        try:
            ch.stop()
        except BaseException:
            pass

    if aborted:
        try:
            print("\nAborted - no config printed.")
        except OSError:
            pass
        sys.exit(exit_code)

    print("")
    if min_marked is not None and max_marked is not None and min_marked < max_marked:
        print("mecha10 servo node config snippet (gpio controller min_us/max_us):")
        print("{")
        print(f'  "min_us": {min_marked},')
        print(f'  "max_us": {max_marked}')
        print("}")
    else:
        print("no config snippet printed: mark both min and max (with min < max) using the min/max commands")
    if centre_marked is not None:
        print(f"Centre pulse width marked: {centre_marked}us (not a servo node config field - the node has no 'centre' option)")
    else:
        print("no centre pulse width marked (use the centre command to mark one)")


if __name__ == "__main__":
    main()
