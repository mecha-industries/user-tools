import concurrent.futures
import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from gpio_fakes import install_fakes

ROBOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOTOR_SETUP_PY = os.path.join(ROBOT_DIR, "motor_setup.py")

L298N_PINS = [12, 17, 18, 22, 23, 27]
PORT_A = {"in1": 17, "in2": 27, "enable": 18}
PORT_B = {"in1": 22, "in2": 23, "enable": 12}

NODE_CONFIG_FIELDS = {"type", "gpio_chip", "motor_a", "motor_b"}
NODE_PIN_FIELDS = {"in1", "in2", "enable", "invert", "active_low"}


def baseline_line():
    return "gpioset " + " ".join(f"{p}=0" for p in L298N_PINS)


def pulse_line(port):
    levels = {p: 0 for p in L298N_PINS}
    levels[port["in1"]] = 1
    levels[port["in2"]] = 0
    levels[port["enable"]] = 1
    return "gpioset " + " ".join(f"{p}={levels[p]}" for p in sorted(levels))


class PtyRunner:
    def __init__(self, args, env, cwd=ROBOT_DIR):
        self.master_fd, slave_fd = pty.openpty()
        self.proc = subprocess.Popen(
            [sys.executable, MOTOR_SETUP_PY] + args,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
        os.close(slave_fd)
        self.buf = b""

    def read_until(self, pattern, timeout=10):
        deadline = time.time() + timeout
        regex = re.compile(pattern.encode())
        while time.time() < deadline:
            if regex.search(self.buf):
                return self.buf.decode("utf-8", "replace")
            r, _, _ = select.select([self.master_fd], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(self.master_fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                self.buf += chunk
        raise AssertionError(f"timed out waiting for {pattern!r}, got: {self.buf.decode('utf-8', 'replace')}")

    def send_line(self, line):
        os.write(self.master_fd, (line + "\n").encode())

    def drain(self, timeout=1.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            r, _, _ = select.select([self.master_fd], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(self.master_fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                self.buf += chunk
            else:
                break

    def wait(self, timeout=15):
        rc = self.proc.wait(timeout=timeout)
        self.drain(0.3)
        return rc

    def text(self):
        return self.buf.decode("utf-8", "replace")

    def close(self):
        try:
            os.close(self.master_fd)
        except OSError:
            pass


def make_env(bin_dir, log_path, version, die=False):
    env = dict(os.environ)
    env["PATH"] = bin_dir + os.pathsep + env["PATH"]
    env["GPIO_FAKE_LOG"] = log_path
    if die:
        env["GPIO_FAKE_DIE"] = "1"
    else:
        env.pop("GPIO_FAKE_DIE", None)
    install_fakes(bin_dir, version)
    return env


def gpioset_lines(log_path):
    with open(log_path) as f:
        return [line.strip() for line in f if line.strip().startswith("gpioset ")]


def no_gpioset_children_remain():
    try:
        out = subprocess.run(["pgrep", "-f", "gpioset"], capture_output=True, text=True, timeout=5)
    except OSError:
        return True
    return out.returncode != 0


def run_identify_both(version=2, port_a_answer=("left", "forward"), port_b_answer=("right", "forward")):
    with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
        env = make_env(bin_dir, log_file.name, version)
        runner = PtyRunner(["--board", "l298n"], env)
        try:
            runner.read_until("Type 'yes'")
            runner.send_line("yes")

            runner.read_until(r"Which wheel moved for port A")
            runner.send_line(port_a_answer[0])
            if port_a_answer[0] != "none":
                runner.read_until(r"spin forward or backward")
                runner.send_line(port_a_answer[1])
            else:
                runner.read_until(r"Retry the pulse")
                runner.send_line("no")

            runner.read_until(r"Which wheel moved for port B")
            runner.send_line(port_b_answer[0])
            if port_b_answer[0] != "none":
                runner.read_until(r"spin forward or backward")
                runner.send_line(port_b_answer[1])
            else:
                runner.read_until(r"Retry the pulse")
                runner.send_line("no")

            rc = runner.wait(timeout=15)
            lines = gpioset_lines(log_file.name)
            text = runner.text()
            return rc, lines, text
        finally:
            runner.close()


class TestWheelDirectionCombinations(unittest.TestCase):
    def test_four_combinations_produce_correct_invert_and_assignment(self):
        cases = [
            ("left", "forward", False),
            ("left", "backward", True),
            ("right", "forward", False),
            ("right", "backward", True),
        ]

        def run_case(wheel, direction, expect_invert):
            other_wheel = "right" if wheel == "left" else "left"
            rc, lines, text = run_identify_both(
                port_a_answer=(wheel, direction),
                port_b_answer=(other_wheel, "forward"),
            )
            return wheel, direction, expect_invert, rc, lines, text

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda c: run_case(*c), cases))

        for wheel, direction, expect_invert, rc, lines, text in results:
            with self.subTest(wheel=wheel, direction=direction):
                self.assertEqual(rc, 0, text)
                match = re.search(r"(\{.*\})", text, re.DOTALL)
                self.assertIsNotNone(match, text)
                config = json.loads(match.group(1))
                self.assertEqual(set(config.keys()), NODE_CONFIG_FIELDS)
                port_key = "motor_a" if wheel == "left" else "motor_b"
                self.assertEqual(set(config[port_key].keys()), NODE_PIN_FIELDS)
                self.assertEqual(config[port_key]["in1"], PORT_A["in1"])
                self.assertEqual(config[port_key]["in2"], PORT_A["in2"])
                self.assertEqual(config[port_key]["enable"], PORT_A["enable"])
                self.assertEqual(config[port_key]["invert"], expect_invert)
                self.assertIn(baseline_line(), lines)
                self.assertIn(pulse_line(PORT_A), lines)
                self.assertIn(pulse_line(PORT_B), lines)
        self.assertTrue(no_gpioset_children_remain())


class TestNoneMovedAndCollisions(unittest.TestCase):
    def test_none_moved_offers_retry_then_likely_causes_and_no_config(self):
        rc, lines, text = run_identify_both(port_a_answer=("none", None), port_b_answer=("right", "forward"))
        self.assertNotEqual(rc, 0)
        self.assertIn("Retry the pulse", text)
        self.assertIn("Likely causes", text.replace("likely causes:", "Likely causes:"))
        self.assertIn("no config printed", text)
        self.assertTrue(no_gpioset_children_remain())

    def test_same_wheel_twice_prints_no_config(self):
        rc, lines, text = run_identify_both(port_a_answer=("left", "forward"), port_b_answer=("left", "forward"))
        self.assertNotEqual(rc, 0)
        self.assertIn("no config printed", text)
        self.assertNotIn('"type": "l298n"', text)
        self.assertTrue(no_gpioset_children_remain())


class TestSignalDuringPulseAndQuestion(unittest.TestCase):
    def test_no_active_pins_while_a_question_is_pending(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = make_env(bin_dir, log_file.name, 2)
            runner = PtyRunner(["--board", "l298n"], env)
            try:
                runner.read_until("Type 'yes'")
                runner.send_line("yes")
                runner.read_until(r"Which wheel moved for port A")
                lines = gpioset_lines(log_file.name)
                self.assertEqual(lines[-1], baseline_line())
                runner.send_line("left")
                runner.read_until(r"spin forward or backward")
                lines = gpioset_lines(log_file.name)
                self.assertEqual(lines[-1], baseline_line())
                runner.send_line("forward")
                runner.read_until(r"Which wheel moved for port B")
                runner.send_line("right")
                runner.read_until(r"spin forward or backward")
                runner.send_line("forward")
                runner.wait(timeout=15)
            finally:
                runner.close()


class TestGposetImmediateDeath(unittest.TestCase):
    def test_gpioset_dying_at_once_is_reported_and_leaves_no_child(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = make_env(bin_dir, log_file.name, 2, die=True)
            runner = PtyRunner(["--board", "l298n"], env)
            try:
                runner.read_until("Type 'yes'")
                runner.send_line("yes")
                rc = runner.wait(timeout=15)
                self.assertNotEqual(rc, 0)
                self.assertIn("error:", runner.text())
            finally:
                runner.close()
        self.assertTrue(no_gpioset_children_remain())


class TestLibgpiodVersionDispatch(unittest.TestCase):
    def _probe(self, version):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = make_env(bin_dir, log_file.name, version)
            runner = PtyRunner(["--board", "l298n"], env)
            try:
                runner.read_until("Type 'yes'")
                runner.send_line("yes")
                runner.read_until(r"Which wheel moved for port A")
                lines = gpioset_lines(log_file.name)
            finally:
                runner.proc.send_signal(signal.SIGTERM)
                runner.wait(timeout=10)
                runner.close()
            return lines

    def test_v1_syntax_accepted(self):
        lines = self._probe(1)
        self.assertTrue(len(lines) >= 1)

    def test_v2_syntax_accepted(self):
        lines = self._probe(2)
        self.assertTrue(len(lines) >= 1)


class TestNotInteractive(unittest.TestCase):
    def test_refuses_without_a_tty(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = make_env(bin_dir, log_file.name, 2)
            result = subprocess.run(
                [sys.executable, MOTOR_SETUP_PY, "--board", "l298n"],
                cwd=ROBOT_DIR,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                stdin=subprocess.DEVNULL,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("interactive", result.stderr.lower())
            self.assertEqual(gpioset_lines(log_file.name), [])


class TestStopSignalRace(unittest.TestCase):
    def _run_one(self, sig_pair):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = make_env(bin_dir, log_file.name, 2)
            runner = PtyRunner(["--board", "l298n"], env)
            try:
                runner.read_until("Type 'yes'")
                runner.send_line("yes")
                runner.read_until(r"Which wheel moved for port A")
                pid = runner.proc.pid
                os.kill(pid, sig_pair[0])
                os.kill(pid, sig_pair[1])
                try:
                    runner.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    runner.proc.kill()
                    runner.wait(timeout=10)
                time.sleep(0.2)
                lines = gpioset_lines(log_file.name)
                ok_pins = not lines or lines[-1] == baseline_line()
                ok_children = no_gpioset_children_remain()
                return ok_pins, ok_children
            finally:
                runner.close()

    def _run_pair_many(self, sig_pair, reps=20):
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(lambda _: self._run_one(sig_pair), range(reps)))
        for i, (ok_pins, ok_children) in enumerate(results):
            self.assertTrue(ok_pins, f"run {i}: pins not left idle after {sig_pair}")
            self.assertTrue(ok_children, f"run {i}: a gpioset child survived after {sig_pair}")

    def test_sighup_then_sigterm_20_times(self):
        self._run_pair_many((signal.SIGHUP, signal.SIGTERM))

    def test_sigint_then_sigterm_20_times(self):
        self._run_pair_many((signal.SIGINT, signal.SIGTERM))


if __name__ == "__main__":
    unittest.main()
