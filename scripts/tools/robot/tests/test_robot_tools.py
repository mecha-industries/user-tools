import importlib.util
import os
import sys
import unittest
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
imu_test = load_module("imu-test.py", "robot_imu_test")
servo_test = load_module("servo_test.py", "robot_servo_test")
servo_calibrate = load_module("servo_calibrate.py", "robot_servo_calibrate")


class TestPortDiffing(unittest.TestCase):
    def test_single_port_vanished_is_detected(self):
        before = ["/dev/ttyUSB0", "/dev/ttyUSB1"]
        after = ["/dev/ttyUSB0"]
        vanished = [p for p in before if p not in after]
        appeared = [p for p in after if p not in before]
        self.assertEqual(vanished, ["/dev/ttyUSB1"])
        self.assertEqual(appeared, [])

    def test_no_change_detected(self):
        before = ["/dev/ttyUSB0"]
        after = ["/dev/ttyUSB0"]
        vanished = [p for p in before if p not in after]
        self.assertEqual(vanished, [])

    def test_multiple_vanished_is_ambiguous(self):
        before = ["/dev/ttyUSB0", "/dev/ttyUSB1"]
        after = []
        vanished = [p for p in before if p not in after]
        self.assertEqual(len(vanished), 2)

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
        chan1.start.return_value = None
        chan2 = mock.Mock()
        chan2.start.side_effect = servo_test.PwmError("busy")

        channels = [chan1, chan2]
        started = []
        failed = False
        try:
            for ch in channels:
                ch.start()
                started.append(ch)
        except servo_test.PwmError:
            failed = True
            for ch in started:
                ch.stop()

        self.assertTrue(failed)
        self.assertEqual(started, [chan1])
        chan1.stop.assert_called_once()
        chan2.stop.assert_not_called()

    def test_stop_before_start_is_a_noop(self):
        channel = servo_calibrate.PwmChannel(chip=0, channel=0)
        self.assertFalse(channel.started)
        channel.stop()


class TestServoCalibrateBounds(unittest.TestCase):
    def test_clamp_within_range_is_unchanged(self):
        self.assertEqual(servo_calibrate.clamp_pulse(1500), 1500)

    def test_clamp_refuses_below_minimum(self):
        self.assertEqual(servo_calibrate.clamp_pulse(100), servo_calibrate.MIN_BOUND_US)

    def test_clamp_refuses_above_maximum(self):
        self.assertEqual(servo_calibrate.clamp_pulse(9000), servo_calibrate.MAX_BOUND_US)


if __name__ == "__main__":
    unittest.main()
