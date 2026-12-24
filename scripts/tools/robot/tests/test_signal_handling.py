import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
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


servo_test = load_module("servo_test.py", "robot_servo_test_sig")
servo_calibrate = load_module("servo_calibrate.py", "robot_servo_calibrate_sig")


class TestStartChannelsSurvivesAnyException(unittest.TestCase):
    def test_keyboard_interrupt_on_second_channel_stops_first(self):
        chan1 = mock.Mock()
        chan2 = mock.Mock()
        chan2.start.side_effect = KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            servo_test.start_channels([chan1, chan2])

        chan1.stop.assert_called_once()
        chan2.stop.assert_not_called()

    def test_terminated_on_third_channel_stops_first_two(self):
        chan1 = mock.Mock()
        chan2 = mock.Mock()
        chan3 = mock.Mock()
        chan3.start.side_effect = servo_test.Terminated(143)

        with self.assertRaises(servo_test.Terminated):
            servo_test.start_channels([chan1, chan2, chan3])

        chan1.stop.assert_called_once()
        chan2.stop.assert_called_once()
        chan3.stop.assert_not_called()

    def test_one_channel_stop_failure_does_not_block_the_others(self):
        chan1 = mock.Mock()
        chan1.stop.side_effect = RuntimeError("boom")
        chan2 = mock.Mock()
        chan3 = mock.Mock()
        chan3.start.side_effect = servo_test.PwmError("busy")

        with self.assertRaises(servo_test.PwmError):
            servo_test.start_channels([chan1, chan2, chan3])

        chan1.stop.assert_called_once()
        chan2.stop.assert_called_once()


def _make_fake_chip(root, chip=0, channels=(0,)):
    chip_dir = root / f"pwmchip{chip}"
    chip_dir.mkdir(parents=True)
    (chip_dir / "export").write_text("")
    (chip_dir / "unexport").write_text("")
    for channel in channels:
        pwm_dir = chip_dir / f"pwm{channel}"
        pwm_dir.mkdir()
        (pwm_dir / "period").write_text("0")
        (pwm_dir / "duty_cycle").write_text("0")
        (pwm_dir / "enable").write_text("0")
    return chip_dir


def _enable_values(chip_dir, channels):
    return [(chip_dir / f"pwm{c}" / "enable").read_text().strip() for c in channels]


def _run_signal_during(script, args, env_root, channels, signum, delay):
    env = dict(os.environ)
    env["SERVO_TEST_PWM_SYSFS_ROOT"] = str(env_root)
    proc = subprocess.Popen(
        [sys.executable, script] + args,
        cwd=ROBOT_DIR,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    time.sleep(delay)
    proc.send_signal(signum)
    try:
        rc = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise
    finally:
        proc.stdin.close()
        proc.stdout.close()
        proc.stderr.close()
    return rc


class TestServoTestRealSignals(unittest.TestCase):
    SCENARIOS = [
        ("during_movement_sigint", signal.SIGINT, 130, 0.6),
        ("during_movement_sigterm", signal.SIGTERM, 143, 0.6),
        ("during_movement_sighup", signal.SIGHUP, 129, 0.6),
    ]

    def _run_one(self, name, signum, expected_rc, delay):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_fake_chip(root, chip=0, channels=(0, 1))
            script = os.path.join(ROBOT_DIR, "servo_test.py")
            rc = _run_signal_during(
                script,
                ["--channels", "0:0", "0:1", "--duration", "5", "--settle", "0.1"],
                root,
                (0, 1),
                signum,
                delay,
            )
            enabled = _enable_values(root / "pwmchip0", (0, 1))
            return name, rc, enabled, expected_rc

    def test_all_signals_during_movement_disable_every_channel(self):
        with ThreadPoolExecutor(max_workers=len(self.SCENARIOS)) as pool:
            results = list(pool.map(lambda s: self._run_one(*s), self.SCENARIOS))
        for name, rc, enabled, expected_rc in results:
            with self.subTest(name=name):
                self.assertEqual(rc, expected_rc)
                self.assertEqual(enabled, ["0", "0"])


class TestServoCalibrateRealSignals(unittest.TestCase):
    SCENARIOS = [
        ("waiting_sigint", signal.SIGINT, 130),
        ("waiting_sigterm", signal.SIGTERM, 143),
        ("waiting_sighup", signal.SIGHUP, 129),
    ]

    def _run_one(self, name, signum, expected_rc):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_fake_chip(root, chip=0, channels=(0,))
            script = os.path.join(ROBOT_DIR, "servo_calibrate.py")
            rc = _run_signal_during(
                script,
                ["--chip", "0", "--channel", "0"],
                root,
                (0,),
                signum,
                0.4,
            )
            enabled = _enable_values(root / "pwmchip0", (0,))
            return name, rc, enabled, expected_rc

    def test_all_signals_while_waiting_for_input_disable_the_channel(self):
        with ThreadPoolExecutor(max_workers=len(self.SCENARIOS)) as pool:
            results = list(pool.map(lambda s: self._run_one(*s), self.SCENARIOS))
        for name, rc, enabled, expected_rc in results:
            with self.subTest(name=name):
                self.assertEqual(rc, expected_rc)
                self.assertEqual(enabled, ["0"])


if __name__ == "__main__":
    unittest.main()
