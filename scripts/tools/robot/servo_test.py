#!/usr/bin/env python3
"""Servo sweep test, driven over the kernel's PWM-chip sysfs interface
(/sys/class/pwm/pwmchip<N>/pwm<M>/...) - mirrors mecha10-work's own
packages/drivers/servo/src/pwm_chip.rs exactly, so this is the real hardware-PWM path, not
lgpio's software-timed pulse train. Requires the PWM channel's device-tree overlay to already be
enabled (e.g. `dtoverlay=pwm-2chan` in /boot/firmware/config.txt on a Pi) and each pwm<M> to be
unexported before this runs.
"""

import argparse
import signal
import sys
import time
from pathlib import Path

MID_US = 1500
PERIOD_NS = 20_000_000

PWM_SYSFS_ROOT = Path("/sys/class/pwm")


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


def stop_all(channels):
    enter_stopping()
    for ch in channels:
        try:
            ch.stop()
        except BaseException:
            pass


def start_channels(channels):
    started = []
    try:
        for ch in channels:
            try:
                ch.start()
            finally:
                if ch.started:
                    started.append(ch)
    except BaseException:
        stop_all(started)
        raise
    return started


def parse_channel(spec: str):
    chip, channel = spec.split(":")
    return int(chip), int(channel)


def main():
    p = argparse.ArgumentParser(description="Servo sweep test over real hardware PWM: mid -> max -> min -> mid")
    p.add_argument(
        "--channels",
        type=parse_channel,
        nargs="+",
        default=[(0, 0), (0, 1)],
        metavar="CHIP:CHANNEL",
        help="pwmchip:channel pairs, e.g. 0:0 0:1 (default matches GPIO12/13 under the pwm-2chan overlay)",
    )
    p.add_argument("--min-us", type=int, default=600)
    p.add_argument("--max-us", type=int, default=2400)
    p.add_argument("--duration", type=float, default=2.0)
    p.add_argument("--tick", type=float, default=0.02)
    p.add_argument("--settle", type=float, default=0.3)
    args = p.parse_args()

    if not sys.platform.startswith("linux"):
        print("error: servo_test.py only works on Linux (needs /sys/class/pwm) - run it on the robot's Pi", file=sys.stderr)
        sys.exit(1)

    install_signal_handlers()

    channels = [PwmChannel(chip, channel) for chip, channel in args.channels]

    def move(us):
        for ch in channels:
            ch.set_pulse_us(us)

    targets = [MID_US, args.max_us, args.min_us, MID_US]
    segment = args.duration / (len(targets) - 1)
    ticks = max(1, int(segment / args.tick))

    try:
        channels = start_channels(channels)
    except PwmError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    except Terminated as e:
        sys.exit(e.exit_code)
    except KeyboardInterrupt:
        sys.exit(130)

    exit_code = 0
    try:
        print(f"channels {args.channels} -> {MID_US}us")
        move(MID_US)
        time.sleep(args.settle)
        for start, end in zip(targets, targets[1:]):
            print(f"channels {args.channels} -> {end}us")
            for i in range(1, ticks + 1):
                move(round(start + (end - start) * i / ticks))
                time.sleep(segment / ticks)
        time.sleep(args.settle)
    except KeyboardInterrupt:
        print()
        exit_code = 130
    except Terminated as e:
        exit_code = e.exit_code
    finally:
        stop_all(channels)

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
