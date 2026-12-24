import os
import signal
import subprocess
import tempfile
import time
import unittest

from gpio_fakes import install_fakes

ROBOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GPIO_TEST_SH = os.path.join(ROBOT_DIR, "gpio-test.sh")


class GpioTestShCase(unittest.TestCase):
    def _env(self, bin_dir, log_path, version, die=False):
        env = dict(os.environ)
        env["PATH"] = bin_dir + os.pathsep + env["PATH"]
        env["GPIO_FAKE_LOG"] = log_path
        if die:
            env["GPIO_FAKE_DIE"] = "1"
        else:
            env.pop("GPIO_FAKE_DIE", None)
        install_fakes(bin_dir, version)
        return env

    def _log_lines(self, log_path):
        with open(log_path) as f:
            return [line.strip() for line in f if line.strip()]


class TestSigintBehavior(unittest.TestCase):
    def test_sigint_exits_130_with_no_gpioset_call_after_it(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = dict(os.environ)
            env["PATH"] = bin_dir + os.pathsep + env["PATH"]
            env["GPIO_FAKE_LOG"] = log_file.name
            env.pop("GPIO_FAKE_DIE", None)
            install_fakes(bin_dir, 2)
            proc = subprocess.Popen(
                ["bash", GPIO_TEST_SH, "--board", "viam", "--yes"],
                cwd=ROBOT_DIR,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(1.5)
            with open(log_file.name) as f:
                calls_before = len([line for line in f if line.strip()])
            proc.send_signal(signal.SIGINT)
            try:
                rc = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
            time.sleep(0.5)
            with open(log_file.name) as f:
                calls_after = len([line for line in f if line.strip()])
            self.assertEqual(rc, 130)
            self.assertEqual(calls_after, calls_before)


class TestSighupBehavior(unittest.TestCase):
    def test_sighup_exits_129_and_releases_pins(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = dict(os.environ)
            env["PATH"] = bin_dir + os.pathsep + env["PATH"]
            env["GPIO_FAKE_LOG"] = log_file.name
            env.pop("GPIO_FAKE_DIE", None)
            install_fakes(bin_dir, 2)
            proc = subprocess.Popen(
                ["bash", GPIO_TEST_SH, "--board", "viam", "--yes"],
                cwd=ROBOT_DIR,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(1.5)
            proc.send_signal(signal.SIGHUP)
            try:
                rc = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
            out, _ = proc.communicate(timeout=5)
            self.assertEqual(rc, 129)
            self.assertIn("Pins released.", out)


class TestGposetImmediateDeath(unittest.TestCase):
    def test_gpioset_dying_at_once_gives_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = dict(os.environ)
            env["PATH"] = bin_dir + os.pathsep + env["PATH"]
            env["GPIO_FAKE_LOG"] = log_file.name
            env["GPIO_FAKE_DIE"] = "1"
            install_fakes(bin_dir, 2)
            result = subprocess.run(
                ["bash", GPIO_TEST_SH, "--board", "l298n", "--yes"],
                cwd=ROBOT_DIR,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)


class TestVersionDispatch(unittest.TestCase):
    def _probe(self, version):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = dict(os.environ)
            env["PATH"] = bin_dir + os.pathsep + env["PATH"]
            env["GPIO_FAKE_LOG"] = log_file.name
            env.pop("GPIO_FAKE_DIE", None)
            install_fakes(bin_dir, version)
            proc = subprocess.Popen(
                ["bash", GPIO_TEST_SH, "--board", "viam", "--yes"],
                cwd=ROBOT_DIR,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(1.0)
            proc.send_signal(signal.SIGINT)
            out, err = proc.communicate(timeout=5)
            return out, err

    def test_v1_syntax_is_accepted(self):
        out, err = self._probe(1)
        self.assertNotIn("unexpected", err)
        self.assertNotIn("expected --mode=signal", err)
        self.assertIn("Detected libgpiod major version: 1", out)

    def test_v2_syntax_is_accepted(self):
        out, err = self._probe(2)
        self.assertNotIn("unexpected", err)
        self.assertNotIn("expected -c flag", err)
        self.assertIn("Detected libgpiod major version: 2", out)


class TestPinLevels(unittest.TestCase):
    def _run_full(self, board):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = dict(os.environ)
            env["PATH"] = bin_dir + os.pathsep + env["PATH"]
            env["GPIO_FAKE_LOG"] = log_file.name
            env.pop("GPIO_FAKE_DIE", None)
            install_fakes(bin_dir, 2)
            subprocess.run(
                ["bash", GPIO_TEST_SH, "--board", board, "--yes"],
                cwd=ROBOT_DIR,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            with open(log_file.name) as f:
                return [line.strip() for line in f if line.strip().startswith("gpioset ")]

    def test_viam_pin_levels_are_exactly_right(self):
        lines = self._run_full("viam")
        baseline = "gpioset 5=1 6=1 13=1 19=1"
        expected_steps = [
            "gpioset 5=1 6=1 13=1 19=0",
            "gpioset 5=1 6=1 13=0 19=1",
            "gpioset 5=1 6=0 13=1 19=1",
            "gpioset 5=0 6=1 13=1 19=1",
        ]
        self.assertIn(baseline, lines)
        for step in expected_steps:
            self.assertIn(step, lines)
        self.assertTrue(all(line == baseline or line in expected_steps for line in lines))

    def test_l298n_pin_levels_are_exactly_right(self):
        lines = self._run_full("l298n")
        baseline = "gpioset 12=0 17=0 18=0 22=0 23=0 27=0"
        expected_steps = [
            "gpioset 12=0 17=1 18=1 22=0 23=0 27=0",
            "gpioset 12=0 17=0 18=1 22=0 23=0 27=1",
            "gpioset 12=1 17=0 18=0 22=1 23=0 27=0",
            "gpioset 12=1 17=0 18=0 22=0 23=1 27=0",
        ]
        self.assertIn(baseline, lines)
        for step in expected_steps:
            self.assertIn(step, lines)
        self.assertTrue(all(line == baseline or line in expected_steps for line in lines))


if __name__ == "__main__":
    unittest.main()
