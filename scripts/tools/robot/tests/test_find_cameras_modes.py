import concurrent.futures
import importlib.util
import os
import stat
import struct
import sys
import tempfile
import unittest
from unittest import mock

ROBOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_module():
    path = os.path.join(ROBOT_DIR, "find_cameras.py")
    spec = importlib.util.spec_from_file_location("robot_find_cameras_modes", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fc = load_module()

NODE_V4L2_FIELDS = {"type", "device_path", "width", "height", "fps", "pixel_format"}

MJPG = struct.unpack("<I", b"MJPG")[0]
YUYV = struct.unpack("<I", b"YUYV")[0]


def pack_fmtdesc(index, pixelformat, description):
    return struct.pack(fc.FMTDESC_FMT, index, fc.V4L2_BUF_TYPE_VIDEO_CAPTURE, 0, description.encode(), pixelformat, 0, b"\x00" * 12)


def pack_frmsize_discrete(index, pixelformat, width, height):
    union = struct.pack("<II", width, height) + b"\x00" * 16
    return struct.pack(fc.FRMSIZE_FMT, index, pixelformat, fc.V4L2_FRMSIZE_TYPE_DISCRETE, union, b"\x00" * 8)


def pack_frmival_discrete(index, pixelformat, width, height, numerator, denominator):
    union = struct.pack("<II", numerator, denominator) + b"\x00" * 16
    return struct.pack(fc.FRMIVAL_FMT, index, pixelformat, width, height, fc.V4L2_FRMIVAL_TYPE_DISCRETE, union, b"\x00" * 8)


def make_fake_ioctl(formats):
    def fake_ioctl(fd, request, buf):
        if request == fc.VIDIOC_QUERYCAP:
            return struct.pack(fc.CAPABILITY_FMT, b"fake", b"fake cam", b"usb-0000:00:00.0-1", 1, fc.V4L2_CAP_VIDEO_CAPTURE, 0, b"\x00" * 12)
        if request == fc.VIDIOC_ENUM_FMT:
            (index,) = struct.unpack("<I", buf[:4])
            if index >= len(formats):
                raise OSError(fc.errno.EINVAL, "no more formats")
            fmt = formats[index]
            return pack_fmtdesc(index, fmt["pixelformat"], fmt["description"])
        if request == fc.VIDIOC_ENUM_FRAMESIZES:
            index, pixelformat = struct.unpack("<II", buf[:8])
            fmt = next((f for f in formats if f["pixelformat"] == pixelformat), None)
            if fmt is None or index >= len(fmt["sizes"]):
                raise OSError(fc.errno.EINVAL, "no more sizes")
            width, height = fmt["sizes"][index]
            return pack_frmsize_discrete(index, pixelformat, width, height)
        if request == fc.VIDIOC_ENUM_FRAMEINTERVALS:
            index, pixelformat, width, height = struct.unpack("<IIII", buf[:16])
            if index >= 1:
                raise OSError(fc.errno.EINVAL, "no more intervals")
            return pack_frmival_discrete(index, pixelformat, width, height, 1, 30)
        raise AssertionError(f"unexpected ioctl request {request:#x}")

    return fake_ioctl


FAKE_FORMATS = [
    {"pixelformat": MJPG, "description": "Motion-JPEG", "sizes": [(1920, 1080), (640, 480)]},
    {"pixelformat": YUYV, "description": "YUYV 4:2:2", "sizes": [(640, 480)]},
]


class TestV4l2Enumeration(unittest.TestCase):
    def test_fourcc_round_trip(self):
        value = struct.unpack("<I", b"MJPG")[0]
        self.assertEqual(fc.fourcc_to_str(value), "MJPG")

    def test_enumerate_v4l2_modes_reports_all_formats_and_sizes(self):
        fake_ioctl = make_fake_ioctl(FAKE_FORMATS)
        with mock.patch.object(fc.os, "open", return_value=3), mock.patch.object(fc.os, "close"), mock.patch.object(
            fc.fcntl, "ioctl", side_effect=fake_ioctl
        ):
            formats, err = fc.enumerate_v4l2_modes("/dev/video0")
        self.assertIsNone(err)
        fourccs = [f["fourcc"] for f in formats]
        self.assertEqual(fourccs, ["MJPG", "YUYV"])
        mjpg = formats[0]
        self.assertEqual(len(mjpg["sizes"]), 2)
        biggest = mjpg["sizes"][0]
        self.assertEqual((biggest["width"], biggest["height"]), (1920, 1080))
        self.assertEqual(biggest["frame_rates"][0]["fps"], 30)

    def test_enumerate_v4l2_modes_permission_denied(self):
        with mock.patch.object(fc.os, "open", side_effect=PermissionError()):
            formats, err = fc.enumerate_v4l2_modes("/dev/video0")
        self.assertIsNone(formats)
        self.assertIn("permission denied", err)
        self.assertIn("video group", err)

    def test_enumerate_v4l2_modes_busy(self):
        with mock.patch.object(fc.os, "open", side_effect=OSError(fc.errno.EBUSY, "busy")):
            formats, err = fc.enumerate_v4l2_modes("/dev/video0")
        self.assertIsNone(formats)
        self.assertIn("busy", err)

    def test_summarize_modes_picks_largest_discrete_size(self):
        fake_ioctl = make_fake_ioctl(FAKE_FORMATS)
        with mock.patch.object(fc.os, "open", return_value=3), mock.patch.object(fc.os, "close"), mock.patch.object(
            fc.fcntl, "ioctl", side_effect=fake_ioctl
        ):
            formats, _err = fc.enumerate_v4l2_modes("/dev/video0")
        summary = fc.summarize_modes(formats)
        self.assertIn("1920x1080", summary)


class TestConfigSuggestion(unittest.TestCase):
    def setUp(self):
        fake_ioctl = make_fake_ioctl(FAKE_FORMATS)
        with mock.patch.object(fc.os, "open", return_value=3), mock.patch.object(fc.os, "close"), mock.patch.object(
            fc.fcntl, "ioctl", side_effect=fake_ioctl
        ):
            self.formats, _err = fc.enumerate_v4l2_modes("/dev/video0")

    def test_suggested_config_only_uses_fields_the_node_accepts(self):
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": "/dev/v4l/by-id/usb-fake-video-index0"}
        config, note = fc.suggest_v4l2_config(cam, self.formats)
        source_keys = set(config["source"].keys())
        self.assertTrue(source_keys.issubset(NODE_V4L2_FIELDS), source_keys)
        self.assertIsNone(note)

    def test_suggested_config_prefers_stable_by_id_path(self):
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": "/dev/v4l/by-id/usb-fake-video-index0"}
        config, _note = fc.suggest_v4l2_config(cam, self.formats)
        self.assertEqual(config["source"]["device_path"], "/dev/v4l/by-id/usb-fake-video-index0")

    def test_suggested_config_warns_when_no_stable_path(self):
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        config, note = fc.suggest_v4l2_config(cam, self.formats)
        self.assertEqual(config["source"]["device_path"], "/dev/video0")
        self.assertIsNotNone(note)
        self.assertIn("reboot", note)

    def test_suggested_config_prefers_moderate_size_over_huge_when_both_hit_30fps(self):
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        config, _note = fc.suggest_v4l2_config(cam, self.formats)
        self.assertEqual(config["source"]["pixel_format"], "MJPG")
        self.assertEqual(config["source"]["width"], 640)
        self.assertEqual(config["source"]["height"], 480)
        self.assertEqual(config["source"]["fps"], 30)

    def test_suggested_config_prefers_fast_mjpg_over_slow_yuyv_at_the_same_huge_size(self):
        formats = [
            {
                "fourcc": "YUYV",
                "description": "YUYV 4:2:2",
                "sizes": [{"type": "discrete", "width": 1920, "height": 1080, "frame_rates": [{"type": "discrete", "fps": 5.0}]}],
            },
            {
                "fourcc": "MJPG",
                "description": "Motion-JPEG",
                "sizes": [{"type": "discrete", "width": 1920, "height": 1080, "frame_rates": [{"type": "discrete", "fps": 30.0}]}],
            },
        ]
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        config, _note = fc.suggest_v4l2_config(cam, formats)
        self.assertEqual(config["source"]["pixel_format"], "MJPG")
        self.assertEqual(config["source"]["fps"], 30)

    def test_suggested_config_falls_back_to_fastest_when_nothing_reaches_30fps(self):
        formats = [
            {
                "fourcc": "YUYV",
                "description": "YUYV 4:2:2",
                "sizes": [{"type": "discrete", "width": 1920, "height": 1080, "frame_rates": [{"type": "discrete", "fps": 5.0}]}],
            }
        ]
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        config, note = fc.suggest_v4l2_config(cam, formats)
        self.assertEqual(config["source"]["fps"], 5)
        self.assertIn("fastest available", note)

    def test_suggested_config_never_invents_an_integer_fps_the_camera_did_not_report(self):
        formats = [
            {
                "fourcc": "MJPG",
                "description": "Motion-JPEG",
                "sizes": [{"type": "discrete", "width": 640, "height": 480, "frame_rates": [{"type": "discrete", "fps": 7.5}]}],
            }
        ]
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        config, note = fc.suggest_v4l2_config(cam, formats)
        self.assertNotEqual(config["source"].get("fps"), 8)
        self.assertNotIn("fps", config["source"])
        self.assertIn("fps omitted", note)

    def test_suggested_config_rounds_a_near_integer_reported_rate(self):
        formats = [
            {
                "fourcc": "MJPG",
                "description": "Motion-JPEG",
                "sizes": [{"type": "discrete", "width": 640, "height": 480, "frame_rates": [{"type": "discrete", "fps": 29.97}]}],
            }
        ]
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        config, _note = fc.suggest_v4l2_config(cam, formats)
        self.assertEqual(config["source"]["fps"], 30)

    def test_suggested_config_omits_fps_when_rate_is_unknown(self):
        formats = [
            {
                "fourcc": "MJPG",
                "description": "Motion-JPEG",
                "sizes": [{"type": "discrete", "width": 640, "height": 480, "frame_rates": []}],
            }
        ]
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        config, note = fc.suggest_v4l2_config(cam, formats)
        self.assertNotIn("fps", config["source"])
        self.assertIn("fps omitted", note)

    def test_suggested_config_is_none_when_node_accepts_no_reported_format(self):
        formats = [{"fourcc": "H265", "description": "x", "sizes": [{"type": "discrete", "width": 640, "height": 480, "frame_rates": []}]}]
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        config, note = fc.suggest_v4l2_config(cam, formats)
        self.assertIsNone(config)
        self.assertIn("no config suggested", note)
        self.assertIn("none of this camera's reported pixel formats are accepted", note)

    def test_suggested_config_is_none_with_distinct_message_when_driver_lists_no_formats(self):
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        config, note = fc.suggest_v4l2_config(cam, [])
        self.assertIsNone(config)
        self.assertIn("does not list its formats", note)
        self.assertNotIn("none of this camera's reported pixel formats are accepted", note)


FAKE_FFMPEG_NORMAL = """#!/usr/bin/env python3
import sys, time
sys.stderr.write("frame=   30 fps= 30 q=-1.0\\n")
time.sleep(0.1)
"""

FAKE_FFMPEG_BUSY = """#!/usr/bin/env python3
import sys
sys.stderr.write("Cannot open video device: Device or resource busy\\n")
sys.exit(1)
"""

FAKE_FFMPEG_PERMISSION = """#!/usr/bin/env python3
import sys
sys.stderr.write("Cannot open video device /dev/video0: Permission denied\\n")
sys.exit(1)
"""

FAKE_FFMPEG_NO_FRAMES = """#!/usr/bin/env python3
import sys
sys.stderr.write("frame=    0 fps=0.0 q=-1.0\\n")
sys.exit(0)
"""

FAKE_FFMPEG_HANG = """#!/usr/bin/env python3
import time
time.sleep(30)
"""

FAKE_FFMPEG_OTHER_ERROR = """#!/usr/bin/env python3
import sys
sys.stderr.write("[v4l2 @ 0x55] Could not set video params: Invalid argument\\n")
sys.exit(1)
"""

FAKE_FFMPEG_INPUT_FORMAT_CHECK = """#!/usr/bin/env python3
import sys
ALLOWED = {"mjpeg", "yuyv422", "h264"}
args = sys.argv[1:]
value = None
if "-input_format" in args:
    value = args[args.index("-input_format") + 1]
if value not in ALLOWED:
    sys.stderr.write("No such input format: %s.\\n" % value)
    sys.exit(22)
sys.stderr.write("frame=   30 fps= 30 q=-1.0\\n")
"""


def _install_fake_ffmpeg(tmpdir, script_body):
    path = os.path.join(tmpdir, "ffmpeg")
    with open(path, "w") as f:
        f.write(script_body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    return path


def _run_scenario(name, script_body, seconds=1):
    with tempfile.TemporaryDirectory() as tmpdir:
        _install_fake_ffmpeg(tmpdir, script_body)
        os.environ["PATH"] = tmpdir + os.pathsep + os.environ.get("PATH", "")
        module = load_module()
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        fps, err = module.measure_fps(cam, seconds)
        return name, fps, err


def _run_mode_scenario(pixel_format, seconds=1):
    with tempfile.TemporaryDirectory() as tmpdir:
        _install_fake_ffmpeg(tmpdir, FAKE_FFMPEG_INPUT_FORMAT_CHECK)
        os.environ["PATH"] = tmpdir + os.pathsep + os.environ.get("PATH", "")
        module = load_module()
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None}
        mode = {"pixel_format": pixel_format, "width": 640, "height": 480, "fps": 30}
        fps, err = module.measure_fps(cam, seconds, mode)
        return pixel_format, fps, err


class TestFrameIntervalRates(unittest.TestCase):
    def test_stepwise_interval_min_fps_and_max_fps(self):
        union = struct.pack("<IIIIII", 333333, 10000000, 2000000, 10000000, 1, 1) + b"\x00" * 4

        def fake_ioctl(fd, request, buf):
            if request == fc.VIDIOC_ENUM_FRAMEINTERVALS:
                index, pixelformat, width, height = struct.unpack("<IIII", buf[:16])
                if index >= 1:
                    raise OSError(fc.errno.EINVAL, "no more intervals")
                return struct.pack(fc.FRMIVAL_FMT, index, pixelformat, width, height, fc.V4L2_FRMIVAL_TYPE_STEPWISE, union, b"\x00" * 8)
            raise AssertionError("unexpected ioctl")

        with mock.patch.object(fc.fcntl, "ioctl", side_effect=fake_ioctl):
            intervals = fc.enum_frame_intervals(3, MJPG, 1920, 1080)

        self.assertEqual(len(intervals), 1)
        self.assertAlmostEqual(intervals[0]["max_fps"], 30.0, places=2)
        self.assertAlmostEqual(intervals[0]["min_fps"], 5.0, places=2)


class TestCrashResilience(unittest.TestCase):
    def test_enotty_on_enum_fmt_is_reported_not_raised(self):
        def fake_ioctl(fd, request, buf):
            if request == fc.VIDIOC_QUERYCAP:
                return struct.pack(fc.CAPABILITY_FMT, b"fake", b"fake cam", b"usb-0", 1, fc.V4L2_CAP_VIDEO_CAPTURE, 0, b"\x00" * 12)
            if request == fc.VIDIOC_ENUM_FMT:
                raise OSError(fc.errno.ENOTTY, "not supported")
            raise AssertionError("unexpected ioctl")

        with mock.patch.object(fc.os, "open", return_value=3), mock.patch.object(fc.os, "close"), mock.patch.object(
            fc.fcntl, "ioctl", side_effect=fake_ioctl
        ):
            formats, err = fc.enumerate_v4l2_modes("/dev/video0")

        self.assertIsNone(err)
        self.assertEqual(formats, [])

    def test_enodev_mid_enumeration_is_reported_not_raised(self):
        def fake_ioctl(fd, request, buf):
            if request == fc.VIDIOC_QUERYCAP:
                return struct.pack(fc.CAPABILITY_FMT, b"fake", b"fake cam", b"usb-0", 1, fc.V4L2_CAP_VIDEO_CAPTURE, 0, b"\x00" * 12)
            if request == fc.VIDIOC_ENUM_FMT:
                raise OSError(fc.errno.ENODEV, "camera unplugged")
            raise AssertionError("unexpected ioctl")

        with mock.patch.object(fc.os, "open", return_value=3), mock.patch.object(fc.os, "close"), mock.patch.object(
            fc.fcntl, "ioctl", side_effect=fake_ioctl
        ):
            formats, err = fc.enumerate_v4l2_modes("/dev/video0")

        self.assertIsNone(formats)
        self.assertIn("disappeared", err)

    def test_one_camera_crashing_does_not_stop_enumeration_of_the_others(self):
        good_ioctl = make_fake_ioctl(FAKE_FORMATS)

        def bad_ioctl(fd, request, buf):
            if request == fc.VIDIOC_QUERYCAP:
                raise OSError(fc.errno.EIO, "camera unplugged")
            raise AssertionError("unexpected ioctl")

        results = []
        with mock.patch.object(fc.os, "open", return_value=3), mock.patch.object(fc.os, "close"):
            with mock.patch.object(fc.fcntl, "ioctl", side_effect=bad_ioctl):
                results.append(fc.enumerate_v4l2_modes("/dev/video0"))
            with mock.patch.object(fc.fcntl, "ioctl", side_effect=good_ioctl):
                results.append(fc.enumerate_v4l2_modes("/dev/video1"))

        self.assertIsNone(results[0][0])
        self.assertIn("disappeared", results[0][1])
        self.assertIsNotNone(results[1][0])
        self.assertIsNone(results[1][1])


class TestMeasureFps(unittest.TestCase):
    def test_scenarios_run_independently_in_parallel(self):
        scenarios = [
            ("normal", FAKE_FFMPEG_NORMAL, 1),
            ("busy", FAKE_FFMPEG_BUSY, 1),
            ("permission_denied", FAKE_FFMPEG_PERMISSION, 1),
            ("no_frames", FAKE_FFMPEG_NO_FRAMES, 1),
            ("hang", FAKE_FFMPEG_HANG, 0),
            ("other_error", FAKE_FFMPEG_OTHER_ERROR, 1),
        ]
        results = {}
        with concurrent.futures.ProcessPoolExecutor(max_workers=len(scenarios)) as pool:
            futures = [pool.submit(_run_scenario, name, body, seconds) for name, body, seconds in scenarios]
            for future in concurrent.futures.as_completed(futures, timeout=20):
                name, fps, err = future.result()
                results[name] = (fps, err)

        self.assertEqual(results["normal"], (30.0, None))

        self.assertIsNone(results["busy"][0])
        self.assertIn("busy", results["busy"][1])

        self.assertIsNone(results["permission_denied"][0])
        self.assertIn("permission denied", results["permission_denied"][1])
        self.assertIn("video group", results["permission_denied"][1])

        self.assertIsNone(results["no_frames"][0])
        self.assertIn("no frames", results["no_frames"][1])

        self.assertIsNone(results["hang"][0])
        self.assertIn("timed out", results["hang"][1])

        self.assertIsNone(results["other_error"][0])
        self.assertIn("Could not set video params", results["other_error"][1])
        self.assertNotIn("no frames received", results["other_error"][1])

    def test_ffmpeg_not_found_reports_install_command(self):
        with mock.patch.object(fc.shutil, "which", return_value=None):
            fps, err = fc.measure_fps({"id": "video0", "device": "/dev/video0", "stable_path": None}, 1)
        self.assertIsNone(fps)
        self.assertIn("ffmpeg not found", err)

    def test_keyboard_interrupt_kills_the_process_and_reraises(self):
        fake_proc = mock.Mock()
        fake_proc.communicate.side_effect = KeyboardInterrupt()
        fake_proc.poll.return_value = None
        with mock.patch.object(fc.shutil, "which", return_value="/usr/bin/ffmpeg"), mock.patch.object(
            fc.subprocess, "Popen", return_value=fake_proc
        ):
            with self.assertRaises(KeyboardInterrupt):
                fc.measure_fps({"id": "video0", "device": "/dev/video0", "stable_path": None}, 1)
        fake_proc.kill.assert_called()

    def test_timeout_kills_the_process_no_leftover(self):
        fake_proc = mock.Mock()
        fake_proc.communicate.side_effect = [fc.subprocess.TimeoutExpired(cmd="ffmpeg", timeout=1), ("", ""), ("", "")]
        fake_proc.poll.return_value = None
        with mock.patch.object(fc.shutil, "which", return_value="/usr/bin/ffmpeg"), mock.patch.object(
            fc.subprocess, "Popen", return_value=fake_proc
        ):
            fps, err = fc.measure_fps({"id": "video0", "device": "/dev/video0", "stable_path": None}, 1)
        self.assertIsNone(fps)
        self.assertIn("timed out", err)
        fake_proc.kill.assert_called()


class TestInputFormatMapping(unittest.TestCase):
    def test_measure_fps_maps_v4l2_fourcc_to_ffmpeg_input_format_name(self):
        with concurrent.futures.ProcessPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(_run_mode_scenario, fourcc) for fourcc in ("MJPG", "YUYV", "H264")]
            results = {}
            for future in concurrent.futures.as_completed(futures, timeout=20):
                fourcc, fps, err = future.result()
                results[fourcc] = (fps, err)

        self.assertEqual(results["MJPG"], (30.0, None))
        self.assertEqual(results["YUYV"], (30.0, None))
        self.assertEqual(results["H264"], (30.0, None))


class TestQuietSuggestMode(unittest.TestCase):
    def test_quiet_suggest_mode_returns_none_for_csi_cameras(self):
        cam = {"id": "0", "device": "csi:0", "stable_path": None, "kind": "csi"}
        self.assertIsNone(fc.quiet_suggest_mode(cam))

    def test_quiet_suggest_mode_returns_source_for_usb_camera_with_good_formats(self):
        fake_ioctl = make_fake_ioctl(FAKE_FORMATS)
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None, "kind": "usb"}
        with mock.patch.object(fc.os, "open", return_value=3), mock.patch.object(fc.os, "close"), mock.patch.object(
            fc.fcntl, "ioctl", side_effect=fake_ioctl
        ):
            mode = fc.quiet_suggest_mode(cam)
        self.assertIsNotNone(mode)
        self.assertEqual(mode["pixel_format"], "MJPG")

    def test_quiet_suggest_mode_returns_none_when_driver_lists_no_formats(self):
        cam = {"id": "video0", "device": "/dev/video0", "stable_path": None, "kind": "usb"}

        def fake_ioctl(fd, request, buf):
            if request == fc.VIDIOC_QUERYCAP:
                return struct.pack(fc.CAPABILITY_FMT, b"fake", b"fake cam", b"usb-0", 1, fc.V4L2_CAP_VIDEO_CAPTURE, 0, b"\x00" * 12)
            if request == fc.VIDIOC_ENUM_FMT:
                raise OSError(fc.errno.EINVAL, "no more formats")
            raise AssertionError("unexpected ioctl")

        with mock.patch.object(fc.os, "open", return_value=3), mock.patch.object(fc.os, "close"), mock.patch.object(
            fc.fcntl, "ioctl", side_effect=fake_ioctl
        ):
            mode = fc.quiet_suggest_mode(cam)
        self.assertIsNone(mode)


if __name__ == "__main__":
    unittest.main()
