#!/usr/bin/env python3
"""Read-only system report for a robot's Raspberry Pi/PC - never drives any hardware.

Reports OS/arch/Python/kernel, Pi model, CPU temperature/throttle state, free disk
and memory, which of I2C/SPI/PWM/GPIO device nodes exist and are accessible to the
current user, group membership, USB serial ports, cameras, which external tools the
other scripts in this directory need, and whether mecha10/mecha10-launcher are
installed. Each problem line states its fix. Modelled on LeRobot's `lerobot-info`.

Does not print wifi SSIDs, IPs, hostnames, serial numbers or usernames.

Usage:
  robot_info.py            Human-readable report
  robot_info.py --json     Same report as JSON, for pasting into a bug report
"""

import argparse
import glob
import grp
import json
import os
import platform
import shutil
import sys


def read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def section_os():
    return {
        "platform": sys.platform,
        "os": platform.system(),
        "os_release": platform.release(),
        "arch": platform.machine(),
        "python_version": platform.python_version(),
    }


def pi_model():
    model = read_text("/proc/device-tree/model")
    if model:
        return model.rstrip("\x00")
    return None


def cpu_temperature_c():
    raw = read_text("/sys/class/thermal/thermal_zone0/temp")
    if raw is None:
        return None, "could not check (no thermal_zone0)"
    try:
        return round(int(raw) / 1000.0, 1), None
    except ValueError:
        return None, "could not check (unreadable thermal_zone0)"


def throttle_status():
    vcgencmd = shutil.which("vcgencmd")
    if not vcgencmd:
        return "could not check (vcgencmd not found - install via: sudo apt install libraspberrypi-bin)"
    import subprocess

    try:
        out = subprocess.run([vcgencmd, "get_throttled"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return "could not check (vcgencmd failed to run)"
    if out.returncode != 0:
        return "could not check (vcgencmd returned an error)"
    value = out.stdout.strip().split("=")[-1]
    try:
        bits = int(value, 16)
    except ValueError:
        return "could not check (unexpected vcgencmd output)"
    if bits == 0:
        return "nothing found (no throttling detected)"
    flags = []
    if bits & 0x1:
        flags.append("under-voltage now")
    if bits & 0x2:
        flags.append("arm frequency capped now")
    if bits & 0x4:
        flags.append("currently throttled")
    if bits & 0x10000:
        flags.append("under-voltage has occurred")
    if bits & 0x40000:
        flags.append("throttling has occurred")
    return ", ".join(flags) if flags else f"nothing found (flags: 0x{bits:x})"


def disk_free_gb(path="/"):
    try:
        usage = shutil.disk_usage(path)
        return round(usage.free / (1024**3), 1)
    except OSError:
        return None


def mem_free_mb():
    meminfo = read_text("/proc/meminfo")
    if not meminfo:
        return None
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    return round(int(parts[1]) / 1024.0)
                except ValueError:
                    return None
    return None


def is_raspberry_pi():
    model = read_text("/proc/device-tree/model")
    return model is not None and "raspberry pi" in model.lower()


def is_usb_video_device(name):
    device_link = f"/sys/class/video4linux/{name}/device"
    try:
        real = os.path.realpath(device_link)
    except OSError:
        return False
    return "/usb" in real


DEVICE_NODES = {
    "i2c": ("/dev/i2c-*", "i2c", "dtparam=i2c_arm=on in /boot/firmware/config.txt, then reboot"),
    "spi": ("/dev/spidev*", "spi", "dtparam=spi=on in /boot/firmware/config.txt, then reboot"),
    "pwm": ("/sys/class/pwm/pwmchip*", "gpio", "dtoverlay=pwm-2chan in /boot/firmware/config.txt, then reboot"),
    "gpio": ("/dev/gpiochip*", "gpio", None),
}


def device_node_report():
    on_pi = is_raspberry_pi()
    report = {}
    for name, (pattern, group, pi_enable_hint) in DEVICE_NODES.items():
        matches = sorted(glob.glob(pattern))
        if not matches:
            if pi_enable_hint and on_pi:
                fix = f"not found - enable it: {pi_enable_hint}"
            elif name == "gpio":
                fix = "not found - no GPIO chip device on this system (installing gpiod will not create one)"
            else:
                fix = "not found"
            report[name] = {"present": False, "accessible": False, "fix": fix}
            continue
        accessible_nodes = [m for m in matches if os.access(m, os.R_OK | os.W_OK)]
        inaccessible_nodes = [m for m in matches if m not in accessible_nodes]
        entry = {"present": True, "nodes": matches, "accessible": len(accessible_nodes) > 0}
        if inaccessible_nodes:
            entry["fix"] = (
                f"permission denied on {', '.join(os.path.basename(n) for n in inaccessible_nodes)} - "
                f"add your user to the {group} group: sudo usermod -aG {group} $USER"
            )
        report[name] = entry
    return report


def group_membership():
    wanted = ["gpio", "i2c", "dialout", "video"]
    try:
        current_gids = set(os.getgroups())
    except OSError:
        current_gids = set()
    result = {}
    for name in wanted:
        try:
            gid = grp.getgrnam(name).gr_gid
        except KeyError:
            result[name] = "could not check (group does not exist on this system)"
            continue
        result[name] = "member" if gid in current_gids else f"not a member - fix: sudo usermod -aG {name} $USER"
    return result


def usb_serial_ports():
    if sys.platform.startswith("linux"):
        return sorted(os.path.basename(p) for p in glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"))
    if sys.platform == "darwin":
        matches = [p for p in glob.glob("/dev/cu.*") if "Bluetooth" not in p and "debug" not in p.lower()]
        return [f"usb-serial-{i}" for i in range(len(matches))]
    return []


def camera_count():
    if sys.platform.startswith("linux"):
        video_dir = "/sys/class/video4linux"
        if not os.path.isdir(video_dir):
            return 0
        count = 0
        for name in os.listdir(video_dir):
            index = read_text(os.path.join(video_dir, name, "index"))
            if index is not None and index != "0":
                continue
            if is_usb_video_device(name):
                count += 1
        return count
    return None


EXTERNAL_TOOLS = ["gpiodetect", "gpioget", "gpioset", "ffmpeg", "rpicam-still", "rpicam-hello", "vcgencmd"]


def tool_report():
    return {tool: ("found" if shutil.which(tool) else "not found") for tool in EXTERNAL_TOOLS}


def mecha10_status():
    return {
        "mecha10": shutil.which("mecha10") is not None or os.path.isdir(os.path.expanduser("~/.mecha10")),
        "mecha10_launcher": shutil.which("mecha10-launcher") is not None,
    }


def build_report():
    temp_c, temp_err = cpu_temperature_c()
    return {
        "os": section_os(),
        "pi_model": pi_model() or "not a Raspberry Pi (or model file unreadable)",
        "cpu_temperature_c": temp_c if temp_c is not None else temp_err,
        "throttle_status": throttle_status(),
        "disk_free_gb": disk_free_gb(),
        "mem_available_mb": mem_free_mb(),
        "devices": device_node_report(),
        "groups": group_membership(),
        "usb_serial_ports": usb_serial_ports(),
        "camera_count": camera_count(),
        "tools": tool_report(),
        "mecha10": mecha10_status(),
    }


def print_human(report):
    print("=== System ===")
    for k, v in report["os"].items():
        print(f"  {k}: {v}")
    print(f"  pi_model: {report['pi_model']}")
    print("")
    print("=== Health ===")
    print(f"  cpu_temperature_c: {report['cpu_temperature_c']}")
    print(f"  throttle_status: {report['throttle_status']}")
    print(f"  disk_free_gb: {report['disk_free_gb']}")
    print(f"  mem_available_mb: {report['mem_available_mb']}")
    print("")
    print("=== Devices ===")
    for name, info in report["devices"].items():
        if info.get("accessible"):
            print(f"  {name}: ok ({', '.join(os.path.basename(n) for n in info['nodes'])})")
        else:
            print(f"  {name}: {info.get('fix')}")
    print("")
    print("=== Groups ===")
    for name, status in report["groups"].items():
        print(f"  {name}: {status}")
    print("")
    print("=== USB serial ports ===")
    if report["usb_serial_ports"]:
        for p in report["usb_serial_ports"]:
            print(f"  {p}")
    else:
        print("  nothing found")
    print("")
    print("=== Cameras ===")
    print(f"  count: {report['camera_count']}")
    print("")
    print("=== External tools ===")
    for tool, path in report["tools"].items():
        print(f"  {tool}: {path}")
    print("")
    print("=== mecha10 ===")
    for k, v in report["mecha10"].items():
        print(f"  {k}: {'installed' if v else 'not found'}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--json", action="store_true", help="output as JSON")
    args = p.parse_args()

    report = build_report()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_human(report)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(1)
