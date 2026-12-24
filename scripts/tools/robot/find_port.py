#!/usr/bin/env python3
"""Find the USB serial port a newly-plugged device is on.

Lists currently-attached USB serial ports, then asks you to unplug the device and
diffs the port list to find which one disappeared - the same approach as LeRobot's
`lerobot-find-port` (Apache-2.0), rewritten here with no dependency on that project.

On Linux this lists /dev/ttyUSB*/ttyACM* and recommends the stable
/dev/serial/by-id/... path for your mecha10 config, since ttyUSB0-style names can
shift between boots. On macOS it lists /dev/cu.* (not /dev/tty.*, and excluding
Bluetooth/debug entries).

Usage:
  find_port.py          Interactive: list, ask you to unplug, diff, report
  find_port.py --list   Only list currently attached ports, then exit
"""

import argparse
import glob
import os
import sys
import time


def linux_ports():
    ports = []
    for path in sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*")):
        ports.append(path)
    return ports


def macos_ports():
    ports = []
    for path in sorted(glob.glob("/dev/cu.*")):
        name = os.path.basename(path)
        if "Bluetooth" in name or "debug" in name.lower():
            continue
        ports.append(path)
    return ports


def diff_ports(before, after):
    vanished = [p for p in before if p not in after]
    appeared = [p for p in after if p not in before]
    return vanished, appeared


def list_ports():
    if sys.platform.startswith("linux"):
        return linux_ports()
    if sys.platform == "darwin":
        return macos_ports()
    return None


def by_id_path(dev_path):
    by_id_dir = "/dev/serial/by-id"
    if not os.path.isdir(by_id_dir):
        return None
    dev_real = os.path.realpath(dev_path)
    try:
        for name in os.listdir(by_id_dir):
            link = os.path.join(by_id_dir, name)
            if os.path.realpath(link) == dev_real:
                return link
    except OSError:
        return None
    return None


def usb_info(dev_path):
    name = os.path.basename(dev_path)
    sys_tty = f"/sys/class/tty/{name}/device"
    link = os.path.realpath(sys_tty) if os.path.exists(sys_tty) else None
    if not link:
        return None
    usb_dir = link
    for _ in range(6):
        if os.path.exists(os.path.join(usb_dir, "idVendor")):
            break
        usb_dir = os.path.dirname(usb_dir)
    else:
        return None
    vendor = read_sysfs(os.path.join(usb_dir, "idVendor"))
    product = read_sysfs(os.path.join(usb_dir, "idProduct"))
    model = read_sysfs(os.path.join(usb_dir, "product"))
    if not vendor or not product:
        return None
    info = f"{vendor}:{product}"
    if model:
        info += f" ({model})"
    return info


def read_sysfs(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def check_openable(dev_path):
    if not os.access(dev_path, os.R_OK | os.W_OK):
        group = None
        try:
            import grp
            st = os.stat(dev_path)
            group = grp.getgrgid(st.st_gid).gr_name
        except (OSError, KeyError, ImportError):
            group = None
        if group:
            return False, f"permission denied accessing {dev_path} - add your user to the {group} group: sudo usermod -aG {group} $USER"
        return False, f"permission denied accessing {dev_path}"
    return True, None


def report_port(dev_path):
    print(f"Port: {dev_path}")
    if sys.platform.startswith("linux"):
        info = usb_info(dev_path)
        if info:
            print(f"  USB ID: {info}")
        stable = by_id_path(dev_path)
        if stable:
            print(f"  Stable path (use this in your config): {stable}")
        else:
            print("  No stable /dev/serial/by-id path found for this device")
    ok, err = check_openable(dev_path)
    if not ok:
        print(f"  warning: {err}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true", help="only list currently attached ports")
    args = p.parse_args()

    if sys.platform not in ("darwin",) and not sys.platform.startswith("linux"):
        print(f"error: find_port.py does not support {sys.platform} - use Linux or macOS", file=sys.stderr)
        sys.exit(1)

    before = list_ports()
    if before is None:
        print(f"error: unsupported platform {sys.platform}", file=sys.stderr)
        sys.exit(1)

    if args.list:
        if not before:
            print("No USB serial ports found.")
            return
        print(f"Found {len(before)} port(s):")
        for port in before:
            report_port(port)
        return

    if not before:
        print("No USB serial ports currently attached. Plug in your device, then re-run this to confirm it's detected, or just unplug/replug now and press Enter.")
    else:
        print(f"Currently attached ports ({len(before)}):")
        for port in before:
            print(f"  {port}")

    print("")
    try:
        input("Unplug the device now, then press Enter...")
    except KeyboardInterrupt:
        print("\nAborted.")
        sys.exit(1)
    except EOFError:
        print("\nAborted: no input available.")
        sys.exit(1)

    time.sleep(0.5)
    after = list_ports()
    vanished, appeared = diff_ports(before, after)

    if len(vanished) == 1 and not appeared:
        print(f"\nFound it: {vanished[0]}")
        report_port(vanished[0])
        return

    if not vanished and not appeared:
        print("\ncould not determine the port: no change detected - did you unplug the right device?", file=sys.stderr)
        sys.exit(1)

    if len(vanished) > 1 or (vanished and appeared):
        print(f"\ncould not determine the port: {len(vanished)} port(s) vanished and {len(appeared)} appeared - unplug only one device at a time", file=sys.stderr)
        for port in vanished:
            print(f"  vanished: {port}", file=sys.stderr)
        for port in appeared:
            print(f"  appeared: {port}", file=sys.stderr)
        sys.exit(1)

    print(f"\ncould not determine the port: a new port appeared ({appeared[0]}) instead of one disappearing - plug devices in, don't unplug, if you want them listed", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nAborted.")
        sys.exit(1)
