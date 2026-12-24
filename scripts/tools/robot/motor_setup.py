#!/usr/bin/env python3
"""Robot wheel-motor wiring setup wizard.

Drives one motor at a time, briefly, and asks which wheel moved and which way,
then prints a mecha10 motor node "controller" config snippet (l298n) built
only from fields that node's config actually accepts - gpio_chip, motor_a
(left wheel), motor_b (right wheel), each with in1/in2/enable/invert/active_low.

This tool never invents wheel_base, wheel_radius or max_velocity - those are
physical measurements/choices the owner must add themselves.

Works with libgpiod v1 and v2 by invoking gpioset (detected the same way
gpio-test.sh does) to hold pin levels. This tool never relies on what level a
line settles to once gpioset releases it - that is undocumented here and may
differ by board/kernel - it always drives an explicit idle level itself
before, between and after every pulse, and again as the very last thing it
does on every exit path.

Usage:
  motor_setup.py --board viam
  motor_setup.py --board l298n
  motor_setup.py --gpio-chip gpiochip4 --port-a-in1 17 --port-a-in2 27 \\
      --port-a-enable 18 --port-b-in1 22 --port-b-in2 23 --port-b-enable 12
"""

import argparse
import atexit
import os
import re
import signal
import subprocess
import sys
import time

PULSE_SECONDS = 0.4
SETTLE_SECONDS = 0.2
SETTER_START_WAIT = 0.15
SETTER_STOP_TIMEOUT = 2.0

BOARD_PRESETS = {
    "viam": {
        "gpio_chip": "gpiochip0",
        "port_a": {"in1": 19, "in2": 13, "enable": None, "active_low": True},
        "port_b": {"in1": 6, "in2": 5, "enable": None, "active_low": True},
    },
    "l298n": {
        "gpio_chip": "gpiochip0",
        "port_a": {"in1": 17, "in2": 27, "enable": 18, "active_low": False},
        "port_b": {"in1": 22, "in2": 23, "enable": 12, "active_low": False},
    },
}


class MotorSetupError(Exception):
    pass


class GpioSetter:
    def __init__(self, chip, major_version):
        self.chip = chip
        self.major_version = major_version
        self.proc = None

    def set_levels(self, pin_values):
        self._stop_proc()
        args = [f"{pin}={level}" for pin, level in sorted(pin_values.items())]
        if self.major_version >= 2:
            cmd = ["gpioset", "-c", self.chip] + args
        else:
            cmd = ["gpioset", "--mode=signal", self.chip] + args
        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        time.sleep(SETTER_START_WAIT)
        if self.proc.poll() is not None:
            rc = self.proc.returncode
            err = ""
            if self.proc.stderr is not None:
                err = self.proc.stderr.read().decode("utf-8", "replace").strip()
            self.proc = None
            raise MotorSetupError(
                f"gpioset exited immediately (rc={rc}) - pins were NOT driven. "
                "This usually means a pin is busy (stop the mecha10 launcher or the motor "
                f"node first if either is running) or the chip/pin numbers are wrong. {err}"
            )

    def _stop_proc(self):
        proc = self.proc
        self.proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=SETTER_STOP_TIMEOUT)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=SETTER_STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            pass

    def stop(self):
        self._stop_proc()

    def has_child(self):
        return self.proc is not None and self.proc.poll() is None


def require_interactive():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise MotorSetupError(
            "refusing to run: this tool must be run from an interactive terminal "
            "(it asks questions while nothing is being driven, and never moves a motor "
            "without a live operator watching)."
        )


def require_linux():
    if not sys.platform.startswith("linux"):
        raise MotorSetupError("motor_setup.py only works on Linux (needs gpiod) - run it on the robot's SBC.")


def require_gpiod_tools():
    for tool in ("gpiodetect", "gpioset", "gpioget"):
        if _which(tool) is None:
            raise MotorSetupError(
                f"'{tool}' not found - install libgpiod's command-line tools: sudo apt install gpiod"
            )


def _which(name):
    path = os.environ.get("PATH", "")
    for directory in path.split(os.pathsep):
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def detect_libgpiod_major():
    try:
        out = subprocess.run(["gpiodetect", "--version"], capture_output=True, text=True, timeout=5)
    except OSError as e:
        raise MotorSetupError(f"failed to run gpiodetect --version: {e}")
    text = (out.stdout or "") + (out.stderr or "")
    match = re.search(r"v?(\d+)\.\d+", text)
    if not match:
        raise MotorSetupError(f"could not parse libgpiod version from: {text.strip()!r}")
    return int(match.group(1))


def detect_chip(preferred_chip):
    try:
        out = subprocess.run(["gpiodetect"], capture_output=True, text=True, timeout=5)
    except OSError as e:
        raise MotorSetupError(f"failed to run gpiodetect: {e}")
    lines = [line for line in out.stdout.splitlines() if line.strip()]
    if not lines:
        raise MotorSetupError("no GPIO chip found - is this a Raspberry Pi / SBC with GPIO?")
    names = [line.split(":")[0].strip() for line in lines]
    if preferred_chip in names:
        return preferred_chip
    for line, name in zip(lines, names):
        if "pinctrl" in line:
            return name
    return names[0]


def probe_chip_access(chip, major_version, probe_pin):
    if major_version >= 2:
        cmd = ["gpioget", "-c", chip, str(probe_pin)]
    else:
        cmd = ["gpioget", chip, str(probe_pin)]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    except OSError as e:
        raise MotorSetupError(f"failed to run gpioget: {e}")
    if result.returncode == 0:
        return
    err = (result.stderr or "").strip()
    lower = err.lower()
    if "permission" in lower:
        raise MotorSetupError(
            f"permission denied accessing {chip}: {err}. "
            "Add your user to the gpio group and re-login: sudo usermod -aG gpio $USER"
        )
    if "busy" in lower or "in use" in lower:
        raise MotorSetupError(
            f"{chip} pin {probe_pin} is busy: {err}. "
            "Something else already has this line - stop the mecha10 launcher or the motor "
            "node if either is running, then try again."
        )
    raise MotorSetupError(f"could not access {chip} (pin {probe_pin}): {err}")


_shutdown_done = False


def _enter_shutdown_once():
    global _shutdown_done
    if _shutdown_done:
        return False
    _shutdown_done = True
    return True


class MotorRig:
    def __init__(self, chip, major_version, port_a, port_b):
        self.chip = chip
        self.setter = GpioSetter(chip, major_version)
        self.port_a = port_a
        self.port_b = port_b
        self._install_handlers()
        atexit.register(self.shutdown)

    def _all_pins(self):
        pins = set()
        for port in (self.port_a, self.port_b):
            pins.add(port["in1"])
            pins.add(port["in2"])
            if port["enable"] is not None:
                pins.add(port["enable"])
        return pins

    def _idle_levels(self):
        levels = {}
        for port in (self.port_a, self.port_b):
            idle = 1 if port["active_low"] else 0
            levels[port["in1"]] = idle
            levels[port["in2"]] = idle
            if port["enable"] is not None:
                levels[port["enable"]] = idle
        return levels

    def go_idle(self):
        self.setter.set_levels(self._idle_levels())

    def pulse_forward(self, port):
        active = 0 if port["active_low"] else 1
        idle = 1 if port["active_low"] else 0
        levels = self._idle_levels()
        levels[port["in1"]] = active
        levels[port["in2"]] = idle
        if port["enable"] is not None:
            levels[port["enable"]] = active
        self.go_idle()
        time.sleep(SETTLE_SECONDS)
        self.setter.set_levels(levels)
        time.sleep(PULSE_SECONDS)
        self.go_idle()
        time.sleep(SETTLE_SECONDS)

    def shutdown(self):
        if not _enter_shutdown_once():
            return
        try:
            self.setter.set_levels(self._idle_levels())
        except MotorSetupError:
            pass
        except Exception:
            pass
        self.setter.stop()

    def _install_handlers(self):
        def handler(signum, frame):
            self.shutdown()
            os._exit(128 + signum)

        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, handler)


def ask_choice(prompt, choices):
    choice_list = "/".join(choices)
    while True:
        try:
            answer = input(f"{prompt} [{choice_list}] > ").strip().lower()
        except EOFError:
            raise MotorSetupError("input closed while waiting for an answer - aborting")
        for choice in choices:
            if answer == choice or (answer and answer[0] == choice[0]):
                return choice
        print(f"please answer one of: {choice_list}")


def confirm_wheels_lifted():
    print("WARNING: this drives real motors. Lift the robot's wheels off the ground and")
    print("secure it before continuing - the wheels will spin.")
    try:
        answer = input("Type 'yes' to confirm the wheels are lifted and continue: ").strip().lower()
    except EOFError:
        raise MotorSetupError("input closed while waiting for confirmation - aborting")
    if answer != "yes":
        raise MotorSetupError("not confirmed - aborting without driving anything")


def run_one_port(rig, port, label):
    rig.pulse_forward(port)
    wheel = ask_choice(f"Which wheel moved for {label}?", ["left", "right", "none"])
    if wheel == "none":
        retry = ask_choice(f"No wheel moved for {label}. Retry the pulse?", ["yes", "no"])
        if retry == "yes":
            rig.pulse_forward(port)
            wheel = ask_choice(f"Which wheel moved for {label}?", ["left", "right", "none"])
    if wheel == "none":
        print(f"{label}: no wheel moved after retrying. Likely causes:")
        print("  - the enable pin isn't wired, or is wired to the wrong pin")
        print("  - this motor's driver channel isn't powered")
        print("  - the wiring between the driver board and this motor is open/disconnected")
        print("  - wrong GPIO chip or pin numbers for this board")
        return None
    direction = ask_choice(f"Did the {wheel} wheel spin forward or backward?", ["forward", "backward"])
    return wheel, direction


def build_config(chip, assignment):
    def pins_block(port, invert):
        block = {"in1": port["in1"], "in2": port["in2"]}
        if port["enable"] is not None:
            block["enable"] = port["enable"]
        block["invert"] = invert
        block["active_low"] = port["active_low"]
        return block

    left_port, left_invert = assignment["left"]
    right_port, right_invert = assignment["right"]
    return {
        "type": "l298n",
        "gpio_chip": chip,
        "motor_a": pins_block(left_port, left_invert),
        "motor_b": pins_block(right_port, right_invert),
    }


def print_config(config):
    import json

    print("")
    print("Paste this into the motor node's config under \"controller\":")
    print(json.dumps(config, indent=2))
    print("")
    print("This snippet only sets gpio_chip/motor_a/motor_b - the node also needs")
    print("wheel_base, wheel_radius and max_velocity, which this tool cannot measure or")
    print("guess. Add those yourself (measured from the real robot), and tune")
    print("pwm_frequency_hz/max_duty_cycle/init_high_pins if the defaults don't fit.")


def parse_args(argv):
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--board", choices=sorted(BOARD_PRESETS), help="use a known board's default wiring")
    p.add_argument("--gpio-chip", help="override the GPIO chip (e.g. gpiochip4 on a Pi 5)")
    p.add_argument("--port-a-in1", type=int, help="custom port A IN1 pin")
    p.add_argument("--port-a-in2", type=int, help="custom port A IN2 pin")
    p.add_argument("--port-a-enable", type=int, help="custom port A enable pin")
    p.add_argument("--port-a-active-low", dest="port_a_active_low", action="store_true", default=None)
    p.add_argument("--port-a-active-high", dest="port_a_active_low", action="store_false")
    p.add_argument("--port-b-in1", type=int, help="custom port B IN1 pin")
    p.add_argument("--port-b-in2", type=int, help="custom port B IN2 pin")
    p.add_argument("--port-b-enable", type=int, help="custom port B enable pin")
    p.add_argument("--port-b-active-low", dest="port_b_active_low", action="store_true", default=None)
    p.add_argument("--port-b-active-high", dest="port_b_active_low", action="store_false")
    return p.parse_args(argv)


def resolve_wiring(args):
    if args.board:
        preset = BOARD_PRESETS[args.board]
        chip = args.gpio_chip or preset["gpio_chip"]
        port_a = dict(preset["port_a"])
        port_b = dict(preset["port_b"])
    else:
        chip = args.gpio_chip or "gpiochip0"
        port_a = {"in1": None, "in2": None, "enable": None, "active_low": False}
        port_b = {"in1": None, "in2": None, "enable": None, "active_low": False}

    if args.port_a_in1 is not None:
        port_a["in1"] = args.port_a_in1
    if args.port_a_in2 is not None:
        port_a["in2"] = args.port_a_in2
    if args.port_a_enable is not None:
        port_a["enable"] = args.port_a_enable
    if args.port_a_active_low is not None:
        port_a["active_low"] = args.port_a_active_low

    if args.port_b_in1 is not None:
        port_b["in1"] = args.port_b_in1
    if args.port_b_in2 is not None:
        port_b["in2"] = args.port_b_in2
    if args.port_b_enable is not None:
        port_b["enable"] = args.port_b_enable
    if args.port_b_active_low is not None:
        port_b["active_low"] = args.port_b_active_low

    if port_a["in1"] is None or port_a["in2"] is None or port_b["in1"] is None or port_b["in2"] is None:
        raise MotorSetupError(
            "no pin wiring given - pass --board viam|l298n, or set --port-a-in1/--port-a-in2 and "
            "--port-b-in1/--port-b-in2 (and optionally --port-a-enable/--port-b-enable) yourself"
        )
    return chip, port_a, port_b


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)

    try:
        require_linux()
        chip_requested, port_a, port_b = resolve_wiring(args)
        require_interactive()
        require_gpiod_tools()

        major_version = detect_libgpiod_major()
        chip = detect_chip(chip_requested)
        probe_pin = port_a["in1"]
        probe_chip_access(chip, major_version, probe_pin)

        confirm_wheels_lifted()

        rig = MotorRig(chip, major_version, port_a, port_b)
        try:
            result_a = run_one_port(rig, port_a, "port A")
            result_b = run_one_port(rig, port_b, "port B")
        finally:
            rig.shutdown()

        if result_a is None or result_b is None:
            print("")
            print("no config printed: both wheels must be identified before a config can be built")
            return 1

        wheel_a, direction_a = result_a
        wheel_b, direction_b = result_b

        if wheel_a == wheel_b:
            print("")
            print(
                f"no config printed: port A and port B were both reported as the '{wheel_a}' wheel. "
                "Check that both motors are actually connected and that you answered for the wheel "
                "that actually moved each time."
            )
            return 1

        assignment = {
            wheel_a: (port_a, direction_a == "backward"),
            wheel_b: (port_b, direction_b == "backward"),
        }
        config = build_config(chip, assignment)
        print_config(config)
        return 0
    except MotorSetupError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
