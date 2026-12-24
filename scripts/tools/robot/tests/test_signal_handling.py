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
WRAPPER = os.path.join(ROBOT_DIR, "tests", "_run_with_fake_pwm_root.py")


def load_module(filename, modname):
    path = os.path.join(ROBOT_DIR, filename)
    spec = importlib.util.spec_from_file_location(modname, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[modname] = module
    spec.loader.exec_module(module)
    return module


servo_test = load_module("servo_test.py", "robot_servo_test_sig")
servo_calibrate = load_module("servo_calibrate.py", "robot_servo_calibrate_sig")


def _mock_channel_that_starts():
    chan = mock.Mock()
    chan.started = False
    chan.start.side_effect = lambda: setattr(chan, "started", True)
    return chan


class TestStartChannelsSurvivesAnyException(unittest.TestCase):
    def test_keyboard_interrupt_on_second_channel_stops_first(self):
        chan1 = _mock_channel_that_starts()
        chan2 = mock.Mock()
        chan2.started = False
        chan2.start.side_effect = KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            servo_test.start_channels([chan1, chan2])

        chan1.stop.assert_called_once()
        chan2.stop.assert_called_once()

    def test_terminated_on_third_channel_stops_first_two(self):
        chan1 = _mock_channel_that_starts()
        chan2 = _mock_channel_that_starts()
        chan3 = mock.Mock()
        chan3.started = False
        chan3.start.side_effect = servo_test.Terminated(143)

        with self.assertRaises(servo_test.Terminated):
            servo_test.start_channels([chan1, chan2, chan3])

        chan1.stop.assert_called_once()
        chan2.stop.assert_called_once()
        chan3.stop.assert_called_once()

    def test_one_channel_stop_failure_does_not_block_the_others(self):
        chan1 = _mock_channel_that_starts()
        chan1.stop.side_effect = RuntimeError("boom")
        chan2 = _mock_channel_that_starts()
        chan3 = mock.Mock()
        chan3.started = False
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


def _spawn(script, args, env_root, slow_enable_writes=False):
    env = dict(os.environ)
    if slow_enable_writes:
        env["_SLOW_ENABLE_WRITES"] = "1"
    return subprocess.Popen(
        [sys.executable, WRAPPER, script, str(env_root)] + args,
        cwd=ROBOT_DIR,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _finish(proc):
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


def _run_signal_during(script, args, env_root, signum, delay):
    proc = _spawn(script, args, env_root)
    time.sleep(delay)
    proc.send_signal(signum)
    return _finish(proc)


def _run_signal_pair_during(script, args, env_root, sig_a, sig_b, delay, gap):
    proc = _spawn(script, args, env_root, slow_enable_writes=True)
    time.sleep(delay)
    proc.send_signal(sig_a)
    if gap > 0:
        time.sleep(gap)
    proc.send_signal(sig_b)
    return _finish(proc)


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
            rc = _run_signal_during(
                "servo_test.py",
                ["--channels", "0:0", "0:1", "--duration", "5", "--settle", "0.1"],
                root,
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
            rc = _run_signal_during(
                "servo_calibrate.py",
                ["--chip", "0", "--channel", "0"],
                root,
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


RUNS_PER_CASE = 20
GAPS = [0, 0.0002, 0.001]
PAIRS = [
    (signal.SIGHUP, signal.SIGTERM),
    (signal.SIGINT, signal.SIGTERM),
]


class TestDoubleSignalBurst(unittest.TestCase):
    def _servo_test_case(self, pair, gap, phase):
        delay = 0.05 if phase == "start" else 0.3
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_fake_chip(root, chip=0, channels=(0, 1))
            rc = _run_signal_pair_during(
                "servo_test.py",
                ["--channels", "0:0", "0:1", "--duration", "2", "--settle", "0.1"],
                root,
                pair[0],
                pair[1],
                delay,
                gap,
            )
            enabled = _enable_values(root / "pwmchip0", (0, 1))
            return rc, enabled

    def _servo_calibrate_case(self, pair, gap, phase):
        delay = 0.05 if phase == "start" else 0.4
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_fake_chip(root, chip=0, channels=(0,))
            rc = _run_signal_pair_during(
                "servo_calibrate.py",
                ["--chip", "0", "--channel", "0"],
                root,
                pair[0],
                pair[1],
                delay,
                gap,
            )
            enabled = _enable_values(root / "pwmchip0", (0,))
            return rc, enabled

    def _burst(self, runner):
        cases = []
        for pair in PAIRS:
            for gap in GAPS:
                for phase in ("start", "movement"):
                    for i in range(RUNS_PER_CASE):
                        cases.append((pair, gap, phase))
        with ThreadPoolExecutor(max_workers=24) as pool:
            results = list(pool.map(lambda c: (c, runner(*c)), cases))
        failures = [
            (case, rc, enabled)
            for case, (rc, enabled) in results
            if any(v != "0" for v in enabled)
        ]
        return failures, len(cases)

    def test_servo_test_double_signal_leaves_pwm_disabled(self):
        failures, total = self._burst(self._servo_test_case)
        self.assertEqual(
            failures,
            [],
            f"{len(failures)}/{total} runs left PWM enabled: {failures[:5]}",
        )

    def test_servo_calibrate_double_signal_leaves_pwm_disabled(self):
        failures, total = self._burst(self._servo_calibrate_case)
        self.assertEqual(
            failures,
            [],
            f"{len(failures)}/{total} runs left PWM enabled: {failures[:5]}",
        )


if __name__ == "__main__":
    unittest.main()
