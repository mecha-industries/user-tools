import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROBOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_module(filename, modname):
    path = os.path.join(ROBOT_DIR, filename)
    spec = importlib.util.spec_from_file_location(modname, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[modname] = module
    spec.loader.exec_module(module)
    return module


find_port = load_module("find_port.py", "robot_find_port")
imu_test = load_module("imu_test.py", "robot_imu_test")
servo_test = load_module("servo_test.py", "robot_servo_test")
servo_calibrate = load_module("servo_calibrate.py", "robot_servo_calibrate")
find_cameras = load_module("find_cameras.py", "robot_find_cameras")
robot_info = load_module("robot_info.py", "robot_robot_info")


class TestPortDiffing(unittest.TestCase):
    def test_single_port_vanished_is_detected(self):
        vanished, appeared = find_port.diff_ports(["/dev/ttyUSB0", "/dev/ttyUSB1"], ["/dev/ttyUSB0"])
        self.assertEqual(vanished, ["/dev/ttyUSB1"])
        self.assertEqual(appeared, [])

    def test_no_change_detected(self):
        vanished, appeared = find_port.diff_ports(["/dev/ttyUSB0"], ["/dev/ttyUSB0"])
        self.assertEqual(vanished, [])
        self.assertEqual(appeared, [])

    def test_multiple_vanished_is_ambiguous(self):
        vanished, appeared = find_port.diff_ports(["/dev/ttyUSB0", "/dev/ttyUSB1"], [])
        self.assertEqual(len(vanished), 2)
        self.assertEqual(appeared, [])

    def test_new_port_appeared_instead_of_vanishing(self):
        vanished, appeared = find_port.diff_ports(["/dev/ttyUSB0"], ["/dev/ttyUSB0", "/dev/ttyUSB1"])
        self.assertEqual(vanished, [])
        self.assertEqual(appeared, ["/dev/ttyUSB1"])

    def test_macos_ports_exclude_bluetooth_and_debug(self):
        with mock.patch.object(find_port.glob, "glob", return_value=[
            "/dev/cu.usbserial-1234",
            "/dev/cu.Bluetooth-Incoming-Port",
            "/dev/cu.debug-console",
        ]):
            ports = find_port.macos_ports()
        self.assertEqual(ports, ["/dev/cu.usbserial-1234"])


class TestI2CDecoding(unittest.TestCase):
    def test_to_signed16_positive(self):
        self.assertEqual(imu_test.to_signed16(0x00, 0x10), 16)

    def test_to_signed16_negative(self):
        self.assertEqual(imu_test.to_signed16(0xFF, 0xFF), -1)

    def test_i2c_bus_read_byte_data_uses_ioctl_and_write_then_read(self):
        with mock.patch.object(imu_test.os, "open", return_value=5), mock.patch.object(
            imu_test.fcntl, "ioctl"
        ) as mock_ioctl, mock.patch.object(imu_test.os, "write") as mock_write, mock.patch.object(
            imu_test.os, "read", return_value=bytes([0x42])
        ) as mock_read:
            bus = imu_test.I2CBus(1)
            value = bus.read_byte_data(0x68, 0x75)
        self.assertEqual(value, 0x42)
        mock_ioctl.assert_called_once_with(5, imu_test.I2C_SLAVE, 0x68)
        mock_write.assert_called_once_with(5, bytes([0x75]))
        mock_read.assert_called_once_with(5, 1)


class TestPwmCleanupOnFailedStart(unittest.TestCase):
    def test_second_channel_failure_stops_first(self):
        chan1 = mock.Mock()
        chan1.started = False
        chan1.start.side_effect = lambda: setattr(chan1, "started", True)
        chan2 = mock.Mock()
        chan2.started = False
        chan2.start.side_effect = servo_test.PwmError("busy")

        with self.assertRaises(servo_test.PwmError):
            servo_test.start_channels([chan1, chan2])

        chan1.stop.assert_called_once()
        chan2.stop.assert_called_once()

    def test_all_channels_start_when_none_fail(self):
        chan1 = mock.Mock()
        chan1.started = False
        chan1.start.side_effect = lambda: setattr(chan1, "started", True)
        chan2 = mock.Mock()
        chan2.started = False
        chan2.start.side_effect = lambda: setattr(chan2, "started", True)
        started = servo_test.start_channels([chan1, chan2])
        self.assertEqual(started, [chan1, chan2])
        chan1.stop.assert_not_called()
        chan2.stop.assert_not_called()

    def test_stop_before_start_is_a_noop(self):
        channel = servo_calibrate.PwmChannel(chip=0, channel=0)
        self.assertFalse(channel.started)
        channel.stop()


class FakeChannel:
    def __init__(self, raise_after_started=None):
        self.started = False
        self._raise_after_started = raise_after_started
        self.stop_calls = 0

    def start(self):
        self.started = True
        if self._raise_after_started is not None:
            raise self._raise_after_started

    def stop(self):
        self.stop_calls += 1
        self.started = False


class TestStartChannelsSignalBetweenStartAndRecording(unittest.TestCase):
    def test_channel_interrupted_right_after_start_succeeds_is_still_stopped(self):
        chan1 = FakeChannel()
        chan2 = FakeChannel(raise_after_started=servo_test.Terminated(130))
        chan3 = FakeChannel()

        with self.assertRaises(servo_test.Terminated):
            servo_test.start_channels([chan1, chan2, chan3])

        self.assertFalse(chan1.started)
        self.assertEqual(chan1.stop_calls, 1)
        self.assertFalse(chan2.started)
        self.assertEqual(chan2.stop_calls, 1)
        self.assertFalse(chan3.started)
        self.assertEqual(chan3.stop_calls, 1)


class FakeServoChannel:
    def __init__(self, chip, channel):
        self.chip = chip
        self.channel = channel
        self.started = False
        self.on = False

    def start(self):
        self.on = True
        self.started = True

    def stop(self):
        self.on = False
        self.started = False

    def set_pulse_us(self, pulse_us):
        pass


class TestMainNeverLeavesAChannelPoweredOnInterrupt(unittest.TestCase):
    ARGV = ["servo_test.py", "--channels", "0:0", "0:1", "--duration", "0.001", "--tick", "1", "--settle", "0"]

    def _run_once(self, main_code, start_code, stop_all_code, final_cleanup_lineno, n):
        created = []

        def fake_channel_ctor(chip, channel):
            ch = FakeServoChannel(chip, channel)
            created.append(ch)
            return ch

        seen = [0]
        fired = [False]
        cutoff = [None]
        detected_lineno = [None]

        def tracer(frame, event, arg):
            if event == "call" and frame.f_code is stop_all_code and detected_lineno[0] is None:
                detected_lineno[0] = frame.f_back.f_lineno
            if frame.f_code is main_code or frame.f_code is start_code:
                frame.f_trace_opcodes = True
                if event == "opcode" and not fired[0]:
                    if (
                        frame.f_code is main_code
                        and final_cleanup_lineno is not None
                        and frame.f_lineno == final_cleanup_lineno
                        and cutoff[0] is None
                    ):
                        cutoff[0] = seen[0]
                    seen[0] += 1
                    if n is not None and seen[0] == n + 1:
                        fired[0] = True
                        raise KeyboardInterrupt
                return tracer
            return None

        with mock.patch.object(servo_test, "PwmChannel", side_effect=fake_channel_ctor), mock.patch.object(
            servo_test.time, "sleep"
        ), mock.patch.object(sys, "argv", self.ARGV):
            sys.settrace(tracer)
            try:
                servo_test.main()
            except SystemExit:
                pass
            except KeyboardInterrupt:
                pass
            finally:
                sys.settrace(None)

        return fired[0], created, cutoff[0], detected_lineno[0]

    def test_interrupt_at_every_instruction_from_first_start_until_final_cleanup_begins(self):
        main_code = servo_test.main.__code__
        start_code = servo_test.start_channels.__code__
        stop_all_code = servo_test.stop_all.__code__

        _, _, _, final_cleanup_lineno = self._run_once(main_code, start_code, stop_all_code, None, None)
        self.assertIsNotNone(final_cleanup_lineno, "main() never called stop_all on the happy path")

        _, _, cutoff, _ = self._run_once(main_code, start_code, stop_all_code, final_cleanup_lineno, None)
        self.assertIsNotNone(cutoff, "the happy path never reached the final stop_all line")

        bad = 0
        for n in range(cutoff):
            fired, created, _, _ = self._run_once(main_code, start_code, stop_all_code, final_cleanup_lineno, n)
            self.assertTrue(fired, f"interrupt point {n} was never reached")
            if any(ch.on for ch in created):
                bad += 1

        self.assertEqual(bad, 0, f"{bad}/{cutoff} interrupt points left a channel powered on")


def _make_fake_channel(module, chip_dir, chip=0, channel=0, pre_exported=False):
    (chip_dir / "export").write_text("")
    (chip_dir / "unexport").write_text("")
    ch = module.PwmChannel(chip, channel)
    ch.chip_path = chip_dir
    ch.channel_path = chip_dir / f"pwm{channel}"
    if pre_exported:
        ch.channel_path.mkdir()
        (ch.channel_path / "period").write_text("0")
        (ch.channel_path / "duty_cycle").write_text("0")
        (ch.channel_path / "enable").write_text("0")
    return ch


class FakeChannelPath:
    def __init__(self, real_path, missing_calls):
        self._real_path = real_path
        self._missing_calls = missing_calls

    def exists(self):
        if self._missing_calls > 0:
            self._missing_calls -= 1
            return False
        return True

    def __truediv__(self, other):
        return self._real_path / other


class TestPwmChannelFakeSysfs(unittest.TestCase):
    def test_start_and_stop_against_already_exported_channel(self):
        with tempfile.TemporaryDirectory() as td:
            chip_dir = Path(td) / "pwmchip0"
            chip_dir.mkdir()
            ch = _make_fake_channel(servo_test, chip_dir, pre_exported=True)
            ch.start()
            self.assertTrue(ch.started)
            self.assertEqual((ch.channel_path / "enable").read_text(), "1")
            ch.stop()
            self.assertFalse(ch.started)
            self.assertEqual((ch.channel_path / "enable").read_text(), "0")
            self.assertEqual((chip_dir / "unexport").read_text(), "")

    def test_start_undoes_export_when_channel_never_appears(self):
        with tempfile.TemporaryDirectory() as td:
            chip_dir = Path(td) / "pwmchip0"
            chip_dir.mkdir()
            ch = _make_fake_channel(servo_test, chip_dir, pre_exported=False)
            with mock.patch.object(servo_test.time, "sleep"):
                with self.assertRaises(servo_test.PwmError):
                    ch.start()
            self.assertFalse(ch._we_exported)
            self.assertEqual((chip_dir / "unexport").read_text(), "0")
            self.assertFalse(ch.started)

    def test_keyboard_interrupt_during_start_undoes_export(self):
        with tempfile.TemporaryDirectory() as td:
            chip_dir = Path(td) / "pwmchip0"
            chip_dir.mkdir()
            real_pwm_dir = chip_dir / "pwm0"
            real_pwm_dir.mkdir()
            (real_pwm_dir / "period").write_text("0")
            (real_pwm_dir / "duty_cycle").write_text("0")
            (real_pwm_dir / "enable").write_text("0")
            (chip_dir / "export").write_text("")
            (chip_dir / "unexport").write_text("")
            ch = servo_test.PwmChannel(0, 0)
            ch.chip_path = chip_dir
            ch.channel_path = FakeChannelPath(real_pwm_dir, missing_calls=1)
            ch._retry_write = mock.Mock(side_effect=[None, None, KeyboardInterrupt])
            with self.assertRaises(KeyboardInterrupt):
                ch.start()
            self.assertFalse(ch._we_exported)
            self.assertFalse(ch._we_enabled)
            self.assertEqual((chip_dir / "unexport").read_text(), "0")

    def test_retry_write_retries_on_permission_error_then_succeeds(self):
        ch = servo_test.PwmChannel(0, 0)
        attempts = {"n": 0}
        written = []

        class FakeFile:
            def write_text(self, value):
                attempts["n"] += 1
                if attempts["n"] < 3:
                    raise PermissionError()
                written.append(value)

        with mock.patch.object(servo_test.time, "sleep"):
            ch._retry_write(FakeFile(), "1")
        self.assertEqual(written, ["1"])
        self.assertEqual(attempts["n"], 3)

    def test_retry_write_raises_after_exhausting_retries(self):
        ch = servo_test.PwmChannel(0, 0)

        class AlwaysDeniedFile:
            def write_text(self, value):
                raise PermissionError("denied")

        with mock.patch.object(servo_test.time, "sleep"):
            with self.assertRaises(PermissionError):
                ch._retry_write(AlwaysDeniedFile(), "1")

    def test_servo_calibrate_channel_undoes_export_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            chip_dir = Path(td) / "pwmchip0"
            chip_dir.mkdir()
            ch = _make_fake_channel(servo_calibrate, chip_dir, pre_exported=False)
            with mock.patch.object(servo_calibrate.time, "sleep"):
                with self.assertRaises(servo_calibrate.PwmError):
                    ch.start()
            self.assertFalse(ch._we_exported)
            self.assertEqual((chip_dir / "unexport").read_text(), "0")


class TestServoCalibrateBounds(unittest.TestCase):
    def test_clamp_within_range_is_unchanged(self):
        self.assertEqual(servo_calibrate.clamp_pulse(1500), 1500)

    def test_clamp_refuses_below_minimum(self):
        self.assertEqual(servo_calibrate.clamp_pulse(100), servo_calibrate.MIN_BOUND_US)

    def test_clamp_refuses_above_maximum(self):
        self.assertEqual(servo_calibrate.clamp_pulse(9000), servo_calibrate.MAX_BOUND_US)


class TestFindCamerasUsbRule(unittest.TestCase):
    def test_is_raspberry_pi_true_for_pi_model(self):
        with mock.patch.object(find_cameras, "read_text", return_value="Raspberry Pi 4 Model B Rev 1.2"):
            self.assertTrue(find_cameras.is_raspberry_pi())

    def test_is_raspberry_pi_false_when_no_model_file(self):
        with mock.patch.object(find_cameras, "read_text", return_value=None):
            self.assertFalse(find_cameras.is_raspberry_pi())

    def test_is_usb_video_device_true_for_usb_path(self):
        with mock.patch.object(
            find_cameras.os.path, "realpath", return_value="/sys/devices/platform/xhci/usb1/1-1/1-1:1.0/video4linux/video0"
        ):
            self.assertTrue(find_cameras.is_usb_video_device("video0"))

    def test_is_usb_video_device_false_for_isp_path(self):
        with mock.patch.object(
            find_cameras.os.path, "realpath", return_value="/sys/devices/platform/rp1/1f00110000.csi/video4linux/video0"
        ):
            self.assertFalse(find_cameras.is_usb_video_device("video0"))

    def test_linux_csi_cameras_skips_check_when_not_raspberry_pi(self):
        warnings = []
        with mock.patch.object(find_cameras, "is_raspberry_pi", return_value=False), mock.patch.object(
            find_cameras.shutil, "which"
        ) as which_mock:
            result = find_cameras.linux_csi_cameras(warnings)
        self.assertEqual(result, [])
        self.assertEqual(warnings, [])
        which_mock.assert_not_called()

    def test_linux_csi_cameras_warns_when_raspberry_pi_missing_rpicam(self):
        warnings = []
        with mock.patch.object(find_cameras, "is_raspberry_pi", return_value=True), mock.patch.object(
            find_cameras.shutil, "which", return_value=None
        ):
            result = find_cameras.linux_csi_cameras(warnings)
        self.assertEqual(result, [])
        self.assertEqual(len(warnings), 1)


class TestRobotInfoPrivacyAndAccuracy(unittest.TestCase):
    def test_group_membership_uses_getgroups_not_getlogin(self):
        fake_gid = 9999
        with mock.patch.object(robot_info.os, "getgroups", return_value=[fake_gid]), mock.patch.object(
            robot_info.grp,
            "getgrnam",
            side_effect=lambda n: mock.Mock(gr_gid=fake_gid if n == "gpio" else fake_gid + 1),
        ):
            result = robot_info.group_membership()
        self.assertEqual(result["gpio"], "member")
        self.assertIn("not a member", result["i2c"])

    def test_group_membership_does_not_call_getlogin(self):
        with mock.patch.object(robot_info.os, "getlogin", side_effect=AssertionError("must not call getlogin")):
            robot_info.group_membership()

    def test_device_node_missing_gpio_does_not_suggest_installing_gpiod(self):
        with mock.patch.object(robot_info.glob, "glob", return_value=[]), mock.patch.object(
            robot_info, "is_raspberry_pi", return_value=False
        ):
            report = robot_info.device_node_report()
        self.assertNotIn("apt install gpiod", report["gpio"]["fix"])

    def test_device_node_pi_config_hint_only_shown_on_pi(self):
        with mock.patch.object(robot_info.glob, "glob", return_value=[]), mock.patch.object(
            robot_info, "is_raspberry_pi", return_value=False
        ):
            report = robot_info.device_node_report()
        self.assertNotIn("config.txt", report["i2c"]["fix"])

    def test_device_node_pi_config_hint_shown_on_pi(self):
        with mock.patch.object(robot_info.glob, "glob", return_value=[]), mock.patch.object(
            robot_info, "is_raspberry_pi", return_value=True
        ):
            report = robot_info.device_node_report()
        self.assertIn("config.txt", report["i2c"]["fix"])

    def test_one_unreadable_node_does_not_mark_whole_bus_inaccessible(self):
        with mock.patch.object(
            robot_info.glob, "glob", return_value=["/dev/i2c-1", "/dev/i2c-20"]
        ), mock.patch.object(robot_info.os, "access", side_effect=lambda path, mode: path == "/dev/i2c-1"):
            report = robot_info.device_node_report()
        self.assertTrue(report["i2c"]["accessible"])
        self.assertIn("i2c-20", report["i2c"]["fix"])

    def test_camera_count_only_counts_usb_video_devices(self):
        with mock.patch.object(robot_info.os.path, "isdir", return_value=True), mock.patch.object(
            robot_info.os, "listdir", return_value=["video0", "video1"]
        ), mock.patch.object(robot_info, "read_text", return_value="0"), mock.patch.object(
            robot_info, "is_usb_video_device", side_effect=lambda n: n == "video0"
        ):
            self.assertEqual(robot_info.camera_count(), 1)

    def test_macos_serial_ports_do_not_leak_device_serial_numbers(self):
        with mock.patch.object(
            robot_info.glob, "glob", return_value=["/dev/cu.usbserial-AB0JUL2C"]
        ), mock.patch.object(robot_info.sys, "platform", "darwin"):
            ports = robot_info.usb_serial_ports()
        self.assertNotIn("AB0JUL2C", "".join(ports))
        self.assertEqual(len(ports), 1)

    def test_tool_report_does_not_leak_absolute_paths(self):
        with mock.patch.object(robot_info.shutil, "which", return_value="/home/alice/.local/bin/ffmpeg"):
            report = robot_info.tool_report()
        for value in report.values():
            self.assertNotIn("/", value)


if __name__ == "__main__":
    unittest.main()
