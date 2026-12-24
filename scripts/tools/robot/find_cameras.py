#!/usr/bin/env python3
"""Find every camera attached to this machine and save one test image per camera.

Lists USB cameras (via /sys/class/video4linux on Linux, preferring stable
/dev/v4l/by-id paths), Pi CSI cameras (via rpicam-hello --list-cameras), and macOS
cameras (via ffmpeg's avfoundation input). Modelled on LeRobot's
`lerobot-find-cameras`, rewritten here with no dependency on that project.

A failing camera does not stop the others - each is attempted independently and a
summary is printed at the end.

Usage:
  find_cameras.py                 List cameras and capture a test image from each
  find_cameras.py --list          Only list cameras, do not capture
  find_cameras.py --out DIR       Where to save test images (default: ./captured_images)
"""

import argparse
import glob
import os
import shutil
import subprocess
import sys


def read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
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


def linux_usb_cameras():
    video_dir = "/sys/class/video4linux"
    if not os.path.isdir(video_dir):
        return []
    cameras = []
    for name in sorted(os.listdir(video_dir)):
        dev_path = f"/dev/{name}"
        index_path = os.path.join(video_dir, name, "index")
        index = read_text(index_path)
        if index is not None and index != "0":
            continue
        if not is_usb_video_device(name):
            continue
        cap_name = read_text(os.path.join(video_dir, name, "name")) or "unknown"
        stable = None
        by_id_dir = "/dev/v4l/by-id"
        if os.path.isdir(by_id_dir):
            dev_real = os.path.realpath(dev_path)
            for entry in os.listdir(by_id_dir):
                link = os.path.join(by_id_dir, entry)
                if os.path.realpath(link) == dev_real:
                    stable = link
                    break
        cameras.append({"id": name, "device": dev_path, "name": cap_name, "stable_path": stable, "kind": "usb"})
    return cameras


def linux_csi_cameras(warnings):
    if not is_raspberry_pi():
        return []
    rpicam_hello = shutil.which("rpicam-hello")
    if not rpicam_hello:
        warnings.append("could not check for Pi CSI cameras: rpicam-hello not found - install it: sudo apt install rpicam-apps")
        return []
    try:
        out = subprocess.run([rpicam_hello, "--list-cameras"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        warnings.append(f"could not check for Pi CSI cameras: rpicam-hello failed to run: {e}")
        return []
    if out.returncode != 0:
        warnings.append("could not check for Pi CSI cameras: rpicam-hello exited with an error")
        return []
    cameras = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if line and line[0].isdigit() and ":" in line:
            idx, _, rest = line.partition(":")
            cameras.append({"id": idx.strip(), "device": f"csi:{idx.strip()}", "name": rest.strip(), "stable_path": None, "kind": "csi"})
    return cameras


def macos_cameras(warnings):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        warnings.append("could not check for cameras: ffmpeg not found - install it: brew install ffmpeg")
        return []
    try:
        out = subprocess.run(
            [ffmpeg, "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    cameras = []
    in_video = False
    for line in out.stderr.splitlines():
        if "AVFoundation video devices" in line:
            in_video = True
            continue
        if "AVFoundation audio devices" in line:
            in_video = False
            continue
        if in_video and "]" in line:
            try:
                idx = line.split("[")[-1].split("]")[0]
                name = line.split("]")[-1].strip()
            except IndexError:
                continue
            if idx.isdigit():
                cameras.append({"id": idx, "device": f"avfoundation:{idx}", "name": name, "stable_path": None, "kind": "usb"})
    return cameras


def list_cameras(warnings):
    if sys.platform.startswith("linux"):
        return linux_usb_cameras() + linux_csi_cameras(warnings)
    if sys.platform == "darwin":
        return macos_cameras(warnings)
    return None


def capture_usb(cam, out_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "ffmpeg not found - install it: sudo apt install ffmpeg"
    device = cam["stable_path"] or cam["device"]
    try:
        result = subprocess.run(
            [ffmpeg, "-y", "-f", "v4l2", "-i", device, "-frames:v", "1", out_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"ffmpeg failed to run: {e}"
    if result.returncode != 0 or not os.path.exists(out_path):
        return False, "ffmpeg exited with an error - run it manually to see details"
    return True, None


def capture_macos(cam, out_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "ffmpeg not found - install it: brew install ffmpeg"
    try:
        result = subprocess.run(
            [ffmpeg, "-y", "-f", "avfoundation", "-framerate", "30", "-i", cam["id"], "-frames:v", "1", out_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"ffmpeg failed to run: {e}"
    if result.returncode != 0 or not os.path.exists(out_path):
        return False, "ffmpeg exited with an error - run it manually to see details"
    return True, None


def capture_csi(cam, out_path):
    rpicam_still = shutil.which("rpicam-still")
    if not rpicam_still:
        return False, "rpicam-still not found - install it: sudo apt install rpicam-apps"
    try:
        result = subprocess.run(
            [rpicam_still, "--camera", cam["id"], "-o", out_path, "-n", "-t", "1000"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"rpicam-still failed to run: {e}"
    if result.returncode != 0 or not os.path.exists(out_path):
        return False, "rpicam-still exited with an error - run it manually to see details"
    return True, None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true", help="only list cameras, do not capture")
    p.add_argument("--out", default="./captured_images", help="directory for test images (default: ./captured_images)")
    p.add_argument("--device", help="only capture this one camera id (see --list for ids)")
    args = p.parse_args()

    if sys.platform not in ("darwin",) and not sys.platform.startswith("linux"):
        print(f"error: find_cameras.py does not support {sys.platform} - use Linux or macOS", file=sys.stderr)
        sys.exit(1)

    warnings = []
    cameras = list_cameras(warnings)
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)

    if not cameras:
        if warnings:
            print("No cameras found (some checks could not run - see warnings above).")
        else:
            print("No cameras found.")
        sys.exit(1 if warnings else 0)

    print(f"Found {len(cameras)} camera(s):")
    for cam in cameras:
        extra = f"  stable path: {cam['stable_path']}" if cam.get("stable_path") else ""
        print(f"  [{cam['kind']}] {cam['id']}  {cam['device']}  {cam['name']}{extra}")

    if args.list:
        sys.exit(1 if warnings else 0)

    if args.device:
        cameras = [c for c in cameras if c["id"] == args.device]
        if not cameras:
            print(f"error: no camera with id '{args.device}' - see --list for ids", file=sys.stderr)
            sys.exit(1)

    os.makedirs(args.out, exist_ok=True)
    print("")
    print("Capturing a test image from each camera...")
    succeeded, failed = [], []
    for cam in cameras:
        out_path = os.path.join(args.out, f"camera_{cam['kind']}_{cam['id']}.jpg")
        if cam["kind"] == "csi":
            ok, err = capture_csi(cam, out_path)
        elif sys.platform == "darwin":
            ok, err = capture_macos(cam, out_path)
        else:
            ok, err = capture_usb(cam, out_path)
        if ok:
            succeeded.append(cam)
            print(f"  ok: {cam['id']} -> {out_path}")
        else:
            failed.append((cam, err))
            print(f"  failed: {cam['id']}: {err}")

    print("")
    print(f"Summary: {len(succeeded)} succeeded, {len(failed)} failed")
    if failed or warnings:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(1)
