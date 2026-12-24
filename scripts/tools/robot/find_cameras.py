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
  find_cameras.py --modes         Also show supported pixel formats/sizes/frame rates
                                   (Linux USB cameras only) and a camera node config
                                   suggestion for each camera, plus a compact summary
  find_cameras.py --modes-full    With --modes, show the full mode list instead of
                                   the compact summary
  find_cameras.py --measure-fps   Measure the real achieved frame rate for a few
                                   seconds per camera (needs ffmpeg)
  find_cameras.py --measure-seconds N   Seconds to measure for (default: 3)

Example:
  find_cameras.py --list --modes --modes-full --measure-fps
      List cameras, show every supported mode per camera, a ready-to-paste camera
      node config, and the real measured frame rate - without capturing images.
"""

import argparse
import errno
import fcntl
import glob
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time


def _ioc(direction, type_char, nr, size):
    return (direction << 30) | (ord(type_char) << 8) | nr | (size << 16)


_IOC_READ = 2
_IOC_WRITE = 1

VIDIOC_QUERYCAP = _ioc(_IOC_READ, "V", 0, 104)
VIDIOC_ENUM_FMT = _ioc(_IOC_READ | _IOC_WRITE, "V", 2, 64)
VIDIOC_ENUM_FRAMESIZES = _ioc(_IOC_READ | _IOC_WRITE, "V", 74, 44)
VIDIOC_ENUM_FRAMEINTERVALS = _ioc(_IOC_READ | _IOC_WRITE, "V", 75, 52)

V4L2_CAP_VIDEO_CAPTURE = 0x00000001
V4L2_BUF_TYPE_VIDEO_CAPTURE = 1

V4L2_FRMSIZE_TYPE_DISCRETE = 1
V4L2_FRMSIZE_TYPE_CONTINUOUS = 2
V4L2_FRMSIZE_TYPE_STEPWISE = 3

V4L2_FRMIVAL_TYPE_DISCRETE = 1
V4L2_FRMIVAL_TYPE_CONTINUOUS = 2
V4L2_FRMIVAL_TYPE_STEPWISE = 3

CAPABILITY_FMT = "<16s32s32sIII12s"
FMTDESC_FMT = "<III32sII12s"
FRMSIZE_FMT = "<III24s8s"
FRMIVAL_FMT = "<IIIII24s8s"

NODE_PIXEL_FORMATS = ("MJPG", "YUYV", "H264")


def fourcc_to_str(value):
    chars = bytes([value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF, (value >> 24) & 0xFF])
    return chars.decode("ascii", errors="replace")


def query_cap(fd):
    buf = struct.pack(CAPABILITY_FMT, b"", b"", b"", 0, 0, 0, b"")
    out = fcntl.ioctl(fd, VIDIOC_QUERYCAP, buf)
    driver, card, bus_info, version, capabilities, device_caps, _reserved = struct.unpack(CAPABILITY_FMT, out)
    return {
        "driver": driver.split(b"\x00", 1)[0].decode("ascii", errors="replace"),
        "card": card.split(b"\x00", 1)[0].decode("ascii", errors="replace"),
        "capabilities": capabilities,
        "device_caps": device_caps,
    }


def enum_pixel_formats(fd):
    formats = []
    index = 0
    while True:
        buf = struct.pack(FMTDESC_FMT, index, V4L2_BUF_TYPE_VIDEO_CAPTURE, 0, b"", 0, 0, b"")
        try:
            out = fcntl.ioctl(fd, VIDIOC_ENUM_FMT, buf)
        except OSError as e:
            if e.errno == errno.EINVAL:
                break
            raise
        _index, _type, flags, description, pixelformat, _mbus, _reserved = struct.unpack(FMTDESC_FMT, out)
        formats.append(
            {
                "fourcc": fourcc_to_str(pixelformat),
                "pixelformat": pixelformat,
                "description": description.split(b"\x00", 1)[0].decode("ascii", errors="replace"),
                "flags": flags,
            }
        )
        index += 1
    return formats


def enum_frame_sizes(fd, pixelformat):
    sizes = []
    index = 0
    while True:
        buf = struct.pack(FRMSIZE_FMT, index, pixelformat, 0, b"\x00" * 24, b"\x00" * 8)
        try:
            out = fcntl.ioctl(fd, VIDIOC_ENUM_FRAMESIZES, buf)
        except OSError as e:
            if e.errno == errno.EINVAL:
                break
            raise
        _index, _pixfmt, size_type, union, _reserved = struct.unpack(FRMSIZE_FMT, out)
        if size_type == V4L2_FRMSIZE_TYPE_DISCRETE:
            width, height = struct.unpack("<II", union[:8])
            sizes.append({"type": "discrete", "width": width, "height": height})
            index += 1
            continue
        if size_type == V4L2_FRMSIZE_TYPE_STEPWISE:
            min_w, max_w, step_w, min_h, max_h, step_h = struct.unpack("<IIIIII", union)
            sizes.append(
                {
                    "type": "stepwise",
                    "min_width": min_w,
                    "max_width": max_w,
                    "step_width": step_w,
                    "min_height": min_h,
                    "max_height": max_h,
                    "step_height": step_h,
                }
            )
            return sizes
        min_w, max_w, step_w, min_h, max_h, step_h = struct.unpack("<IIIIII", union)
        sizes.append(
            {
                "type": "continuous",
                "min_width": min_w,
                "max_width": max_w,
                "min_height": min_h,
                "max_height": max_h,
            }
        )
        return sizes
    return sizes


def enum_frame_intervals(fd, pixelformat, width, height):
    intervals = []
    index = 0
    while True:
        buf = struct.pack(FRMIVAL_FMT, index, pixelformat, width, height, 0, b"\x00" * 24, b"\x00" * 8)
        try:
            out = fcntl.ioctl(fd, VIDIOC_ENUM_FRAMEINTERVALS, buf)
        except OSError as e:
            if e.errno == errno.EINVAL:
                break
            raise
        _index, _pixfmt, _w, _h, ival_type, union, _reserved = struct.unpack(FRMIVAL_FMT, out)
        if ival_type == V4L2_FRMIVAL_TYPE_DISCRETE:
            numerator, denominator = struct.unpack("<II", union[:8])
            fps = denominator / numerator if numerator else 0
            intervals.append({"type": "discrete", "fps": fps})
            index += 1
            continue
        min_num, min_den, max_num, max_den, step_num, step_den = struct.unpack("<IIIIII", union)
        min_fps = max_den / min_num if min_num else 0
        max_fps = min_den / max_num if max_num else 0
        intervals.append(
            {
                "type": "stepwise" if ival_type == V4L2_FRMIVAL_TYPE_STEPWISE else "continuous",
                "min_fps": min_fps,
                "max_fps": max_fps,
            }
        )
        return intervals
    return intervals


def enumerate_v4l2_modes(device_path):
    try:
        fd = os.open(device_path, os.O_RDWR | os.O_NONBLOCK)
    except PermissionError:
        return None, "permission denied - add yourself to the video group: sudo usermod -aG video $USER (then log out and back in)"
    except OSError as e:
        if e.errno == errno.EBUSY:
            return None, "busy - another process is using this camera"
        return None, f"could not open device: {e}"
    try:
        try:
            cap = query_cap(fd)
        except OSError as e:
            return None, f"VIDIOC_QUERYCAP failed: {e}"
        if not (cap["capabilities"] & V4L2_CAP_VIDEO_CAPTURE):
            return None, "device does not report video capture capability"
        formats = []
        for fmt in enum_pixel_formats(fd):
            sizes = []
            for size in enum_frame_sizes(fd, fmt["pixelformat"]):
                entry = dict(size)
                if size["type"] == "discrete":
                    entry["frame_rates"] = enum_frame_intervals(fd, fmt["pixelformat"], size["width"], size["height"])
                sizes.append(entry)
            formats.append({"fourcc": fmt["fourcc"], "description": fmt["description"], "sizes": sizes})
        return formats, None
    finally:
        os.close(fd)


def summarize_modes(formats):
    parts = []
    for fmt in formats:
        discrete = [s for s in fmt["sizes"] if s["type"] == "discrete"]
        if discrete:
            best = max(discrete, key=lambda s: s["width"] * s["height"])
            rates = best.get("frame_rates") or []
            max_fps = max((r["fps"] for r in rates if r["type"] == "discrete"), default=None)
            fps_str = f"@{max_fps:g}fps" if max_fps else ""
            parts.append(f"{fmt['fourcc']} up to {best['width']}x{best['height']}{fps_str}")
        else:
            parts.append(f"{fmt['fourcc']} ({len(fmt['sizes'])} size range(s))")
    return "; ".join(parts) if parts else "no modes reported"


def print_modes_full(formats):
    for fmt in formats:
        print(f"      {fmt['fourcc']}  ({fmt['description']})")
        for size in fmt["sizes"]:
            if size["type"] == "discrete":
                rates = size.get("frame_rates") or []
                rate_strs = []
                for r in rates:
                    if r["type"] == "discrete":
                        rate_strs.append(f"{r['fps']:g}fps")
                    else:
                        rate_strs.append(f"{r['min_fps']:g}-{r['max_fps']:g}fps")
                rate_str = ", ".join(rate_strs) if rate_strs else "unknown fps"
                print(f"        {size['width']}x{size['height']}  [{rate_str}]")
            elif size["type"] == "stepwise":
                print(
                    f"        {size['min_width']}x{size['min_height']} to {size['max_width']}x{size['max_height']}"
                    f" step {size['step_width']}x{size['step_height']}"
                )
            else:
                print(
                    f"        {size['min_width']}x{size['min_height']} to {size['max_width']}x{size['max_height']}"
                    " (continuous)"
                )


def suggest_v4l2_config(cam, formats):
    best = None
    for fmt in formats:
        if fmt["fourcc"] not in NODE_PIXEL_FORMATS:
            continue
        for size in fmt["sizes"]:
            if size["type"] != "discrete":
                continue
            rates = size.get("frame_rates") or []
            max_fps = max((r["fps"] for r in rates if r["type"] == "discrete"), default=30)
            score = size["width"] * size["height"]
            if best is None or score > best[0]:
                best = (score, fmt["fourcc"], size["width"], size["height"], int(round(max_fps)) or 30)
    device_note = None
    if cam.get("stable_path"):
        device_path = cam["stable_path"]
    else:
        device_path = cam["device"]
        device_note = (
            f"note: {cam['device']} can change across reboots - no /dev/v4l/by-id path was found for this "
            "camera, so this suggestion uses the unstable device path"
        )
    source = {"type": "v4l2", "device_path": device_path}
    if best:
        _score, fourcc, width, height, fps = best
        source.update({"width": width, "height": height, "fps": fps, "pixel_format": fourcc})
    config = {"source": source}
    return config, device_note


FFMPEG_NOT_FOUND = {
    "linux": "ffmpeg not found - install it: sudo apt install ffmpeg",
    "darwin": "ffmpeg not found - install it: brew install ffmpeg",
}


def measure_fps(cam, seconds):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None, FFMPEG_NOT_FOUND.get("darwin" if sys.platform == "darwin" else "linux")

    if sys.platform == "darwin":
        cmd = [ffmpeg, "-f", "avfoundation", "-framerate", "30", "-i", cam["id"], "-t", str(seconds), "-f", "null", "-"]
    else:
        device = cam["stable_path"] or cam["device"]
        cmd = [ffmpeg, "-f", "v4l2", "-i", device, "-t", str(seconds), "-f", "null", "-"]

    proc = None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            _out, err = proc.communicate(timeout=seconds + 2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return None, "timed out waiting for ffmpeg - no frames received"
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"ffmpeg failed to run: {e}"
    except KeyboardInterrupt:
        if proc is not None:
            proc.kill()
            proc.communicate()
        raise
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.communicate()

    if "Permission denied" in err or "permission denied" in err:
        return None, "permission denied - add yourself to the video group: sudo usermod -aG video $USER (then log out and back in)"
    if "Device or resource busy" in err:
        return None, "busy - another process is using this camera"

    fps_matches = re.findall(r"fps=\s*([\d.]+)", err)
    frame_matches = re.findall(r"frame=\s*(\d+)", err)
    last_frame_count = int(frame_matches[-1]) if frame_matches else 0
    if last_frame_count == 0:
        return None, "no frames received from camera"
    if fps_matches:
        return float(fps_matches[-1]), None
    return last_frame_count / seconds, None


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
    p.add_argument(
        "--modes",
        action="store_true",
        help="show supported pixel formats/sizes/frame rates (Linux USB cameras only) and a "
        "camera node config suggestion for each camera",
    )
    p.add_argument("--modes-full", action="store_true", help="with --modes, show the full mode list, not a summary")
    p.add_argument("--measure-fps", action="store_true", help="measure the real achieved frame rate (needs ffmpeg)")
    p.add_argument("--measure-seconds", type=int, default=3, help="seconds to measure frame rate for (default: 3)")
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

    mode_failed = False
    if args.modes:
        print("")
        if sys.platform == "darwin":
            print("Modes: not available on macOS - V4L2 mode enumeration is Linux-only.")
        else:
            for cam in cameras:
                if cam["kind"] != "usb":
                    continue
                device = cam["stable_path"] or cam["device"]
                print(f"  [{cam['id']}] {device}")
                formats, err = enumerate_v4l2_modes(device)
                if err:
                    print(f"    could not enumerate modes: {err}")
                    mode_failed = True
                    continue
                if args.modes_full:
                    print_modes_full(formats)
                else:
                    print(f"    {summarize_modes(formats)}")
                config, device_note = suggest_v4l2_config(cam, formats)
                print("    suggested camera node config:")
                for line in json.dumps(config, indent=2).splitlines():
                    print(f"      {line}")
                if device_note:
                    print(f"    {device_note}")

    if args.measure_fps:
        print("")
        for cam in cameras:
            if cam["kind"] == "csi":
                print(f"  [{cam['id']}] measuring frame rate is not supported for CSI cameras")
                continue
            print(f"  [{cam['id']}] measuring for {args.measure_seconds}s...")
            fps, err = measure_fps(cam, args.measure_seconds)
            if err:
                print(f"    could not measure: {err}")
                mode_failed = True
            else:
                print(f"    measured ~{fps:.1f} fps")

    if args.list:
        sys.exit(1 if (warnings or mode_failed) else 0)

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
    if failed or warnings or mode_failed:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(1)
