import concurrent.futures
import importlib.util
import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from gpio_fakes import install_fakes

ROBOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOTOR_SETUP_PY = os.path.join(ROBOT_DIR, "motor_setup.py")


def _load_motor_setup_module():
    spec = importlib.util.spec_from_file_location("motor_setup_under_test", MOTOR_SETUP_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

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


def _add_pid_logging(bin_dir):
    path = os.path.join(bin_dir, "gpioset")
    with open(path) as f:
        lines = f.readlines()
    lines.insert(1, 'echo "GPIOSET_PID $$" >> "$GPIO_FAKE_LOG"\n')
    with open(path, "w") as f:
        f.writelines(lines)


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
    _add_pid_logging(bin_dir)
    return env


def gpioset_lines(log_path):
    with open(log_path) as f:
        return [line.strip() for line in f if line.strip().startswith("gpioset ")]


def recorded_gpioset_pids(log_path):
    pids = []
    with open(log_path) as f:
        for line in f:
            line = line.strip()
            if line.startswith("GPIOSET_PID "):
                pids.append(int(line.split()[1]))
    return pids


def _pid_alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            state = f.read().rsplit(")", 1)[1].split()[0]
        return state != "Z"
    except OSError:
        return False


def no_gpioset_children_remain(log_path):
    return not any(_pid_alive(pid) for pid in recorded_gpioset_pids(log_path))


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
            ok_children = no_gpioset_children_remain(log_file.name)
            return rc, lines, text, ok_children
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
            rc, lines, text, ok_children = run_identify_both(
                port_a_answer=(wheel, direction),
                port_b_answer=(other_wheel, "forward"),
            )
            return wheel, direction, expect_invert, rc, lines, text, ok_children

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda c: run_case(*c), cases))

        for wheel, direction, expect_invert, rc, lines, text, ok_children in results:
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
                self.assertTrue(ok_children)


class TestNoneMovedAndCollisions(unittest.TestCase):
    def test_none_moved_and_same_wheel_twice_cases_in_parallel(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            none_moved_future = pool.submit(
                run_identify_both, port_a_answer=("none", None), port_b_answer=("right", "forward")
            )
            same_wheel_future = pool.submit(
                run_identify_both, port_a_answer=("left", "forward"), port_b_answer=("left", "forward")
            )
            rc, lines, text, ok_children = none_moved_future.result()
            self.assertNotEqual(rc, 0)
            self.assertIn("Retry the pulse", text)
            self.assertIn("Likely causes", text.replace("likely causes:", "Likely causes:"))
            self.assertIn("no config printed", text)
            self.assertIn("--hold-high", text)
            self.assertTrue(ok_children)

            rc, lines, text, ok_children = same_wheel_future.result()
            self.assertNotEqual(rc, 0)
            self.assertIn("no config printed", text)
            self.assertNotIn('"type": "l298n"', text)
            self.assertTrue(ok_children)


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
            self.assertTrue(no_gpioset_children_remain(log_file.name))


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

    def test_v1_and_v2_syntax_accepted(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            v1_future = pool.submit(self._probe, 1)
            v2_future = pool.submit(self._probe, 2)
            self.assertTrue(len(v1_future.result()) >= 1)
            self.assertTrue(len(v2_future.result()) >= 1)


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


class TestEnablePinMatchesDriver(unittest.TestCase):
    def test_idle_enable_pin_is_low_not_inverted_by_active_low(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = make_env(bin_dir, log_file.name, 2)
            runner = PtyRunner(["--board", "viam"], env)
            try:
                runner.read_until("Type 'yes'")
                runner.send_line("yes")
                runner.read_until(r"Which wheel moved for port A")
            finally:
                runner.proc.send_signal(signal.SIGTERM)
                runner.wait(timeout=10)
                runner.close()
            lines = gpioset_lines(log_file.name)
            self.assertTrue(lines)
            for line in lines:
                levels = dict(part.split("=") for part in line[len("gpioset ") :].split())
                if "18" in levels:
                    self.assertEqual(levels["18"], "0")


class TestDuplicateAndNegativePins(unittest.TestCase):
    def test_duplicate_pin_rejected_before_driving_anything(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = make_env(bin_dir, log_file.name, 2)
            result = subprocess.run(
                [
                    sys.executable,
                    MOTOR_SETUP_PY,
                    "--port-a-in1",
                    "17",
                    "--port-a-in2",
                    "27",
                    "--port-b-in1",
                    "17",
                    "--port-b-in2",
                    "23",
                ],
                cwd=ROBOT_DIR,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("duplicate", result.stderr.lower() + result.stdout.lower())
            self.assertEqual(gpioset_lines(log_file.name), [])

    def test_negative_pin_rejected_before_driving_anything(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = make_env(bin_dir, log_file.name, 2)
            result = subprocess.run(
                [
                    sys.executable,
                    MOTOR_SETUP_PY,
                    "--port-a-in1",
                    "-1",
                    "--port-a-in2",
                    "27",
                    "--port-b-in1",
                    "22",
                    "--port-b-in2",
                    "23",
                ],
                cwd=ROBOT_DIR,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(gpioset_lines(log_file.name), [])


class TestChipResolutionNoFallbackToFirst(unittest.TestCase):
    def test_missing_requested_chip_with_no_pinctrl_label_errors(self):
        with tempfile.TemporaryDirectory() as bin_dir, tempfile.NamedTemporaryFile() as log_file:
            env = make_env(bin_dir, log_file.name, 2)
            gpiodetect_path = os.path.join(bin_dir, "gpiodetect")
            with open(gpiodetect_path, "w") as f:
                f.write(
                    '#!/usr/bin/env bash\n'
                    'if [ "$1" = "--version" ]; then echo "gpiodetect (libgpiod) 2.1.1"; exit 0; fi\n'
                    'echo "gpiochip9 [some-other-label] (10 lines)"\n'
                )
            os.chmod(gpiodetect_path, 0o755)
            runner = PtyRunner(["--board", "l298n", "--gpio-chip", "gpiochip0"], env)
            try:
                rc = runner.wait(timeout=15)
                text = runner.text()
            finally:
                runner.close()
            self.assertNotEqual(rc, 0)
            self.assertIn("gpiochip0", text)
            self.assertIn("error", text.lower())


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
                ok_children = no_gpioset_children_remain(log_file.name)
                return ok_pins, ok_children
            finally:
                runner.close()

    def test_sighup_and_sigint_then_sigterm_20_times_each(self):
        sig_pairs = [(signal.SIGHUP, signal.SIGTERM), (signal.SIGINT, signal.SIGTERM)]
        jobs = [sig_pair for sig_pair in sig_pairs for _ in range(20)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(self._run_one, jobs))
        for i, ((ok_pins, ok_children), sig_pair) in enumerate(zip(results, jobs)):
            self.assertTrue(ok_pins, f"run {i}: pins not left idle after {sig_pair}")
            self.assertTrue(ok_children, f"run {i}: a gpioset child survived after {sig_pair}")


BURST_FAKE_GPIOSET = """#!/usr/bin/env python3
import os, signal, sys, time
args = sys.argv[1:]
args = args[2:]
open(os.environ["GLOG"], "a").write("start %d %s\\n" % (os.getpid(), " ".join(args)))


def bye(*_):
    open(os.environ["GLOG"], "a").write("stop %d\\n" % os.getpid())
    os._exit(0)


signal.signal(signal.SIGTERM, bye)
while True:
    time.sleep(0.05)
"""

BURST_FAKE_GPIOGET = "#!/bin/sh\necho 0\n"

BURST_FAKE_GPIODETECT = (
    '#!/bin/sh\n[ "$1" = --version ] && echo "gpiodetect (libgpiod) v2.1.1" '
    '|| echo "gpiochip0 [pinctrl-bcm2711] (58 lines)"\n'
)

BURST_IDLE = {"5=1", "6=1", "13=1", "19=1"}


def _burst_alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def _burst_run_one(job):
    first, second, gap, delay = job
    with tempfile.TemporaryDirectory() as d:
        bin_dir = os.path.join(d, "bin")
        os.mkdir(bin_dir)
        log_path = os.path.join(d, "log")
        with open(log_path, "w"):
            pass
        for name, content in (
            ("gpioset", BURST_FAKE_GPIOSET),
            ("gpioget", BURST_FAKE_GPIOGET),
            ("gpiodetect", BURST_FAKE_GPIODETECT),
        ):
            p = os.path.join(bin_dir, name)
            with open(p, "w") as f:
                f.write(content)
            os.chmod(p, 0o755)
        master_fd, slave_fd = pty.openpty()
        env = dict(os.environ)
        env["PATH"] = bin_dir + os.pathsep + env["PATH"]
        env["GLOG"] = log_path
        proc = subprocess.Popen(
            [sys.executable, MOTOR_SETUP_PY, "--board", "viam"],
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            start_new_session=True,
        )
        os.close(slave_fd)
        time.sleep(0.25)
        os.write(master_fd, b"yes\n")

        def log_lines():
            with open(log_path) as f:
                return f.read().splitlines()

        def active():
            return any(
                line.startswith("start") and set(line.split()[2:]) != BURST_IDLE for line in log_lines()
            )

        end = time.time() + 8
        while time.time() < end and not active():
            time.sleep(0.005)
        time.sleep(delay)
        os.kill(proc.pid, first)
        if second:
            time.sleep(gap)
            try:
                os.kill(proc.pid, second)
            except ProcessLookupError:
                pass
        try:
            proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.kill()
            return "hung"
        time.sleep(0.3)
        try:
            os.close(master_fd)
        except OSError:
            pass
        split_lines = [line.split() for line in log_lines()]
        starts = [line for line in split_lines if line[0] == "start"]
        left = [line for line in starts if _burst_alive(int(line[1]))]
        for line in left:
            try:
                os.kill(int(line[1]), signal.SIGKILL)
            except ProcessLookupError:
                pass
        if any(set(line[2:]) != BURST_IDLE for line in left):
            return "MOTOR STILL DRIVEN"
        if left:
            return "idle gpioset left behind"
        if not starts:
            return "no gpioset ever ran"
        return "ok" if set(starts[-1][2:]) == BURST_IDLE else "last level not idle"


class TestSignalBurstMatrix(unittest.TestCase):
    def test_single_and_double_signal_bursts_always_end_idle_with_no_child(self):
        hup, term, intr = signal.SIGHUP, signal.SIGTERM, signal.SIGINT
        jobs = [(x, None, 0, dl) for x in (hup, term, intr) for dl in (0, 0.05, 0.2) for _ in range(2)]
        jobs += [
            (a, term, g, dl)
            for a in (hup, intr)
            for g in (0, 0.0005, 0.02, 0.1)
            for dl in (0, 0.1)
            for _ in range(2)
        ]
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(_burst_run_one, jobs))
        bad = [r for r in results if r != "ok"]
        self.assertEqual(bad, [], f"results: {results}")


class TestStopProcKeepsProcUntilConfirmedDead(unittest.TestCase):
    def test_signal_during_stop_proc_only_fires_after_old_gpioset_is_dead(self):
        module = _load_motor_setup_module()
        module.SETTER_STOP_TIMEOUT = 0.3

        old_proc = subprocess.Popen(
            ["sh", "-c", "trap : TERM; sleep 5"],
            start_new_session=True,
        )
        setter = module.GpioSetter("fake-chip", 2)
        setter.proc = old_proc

        fired = []
        old_handler = signal.getsignal(signal.SIGTERM)

        def handler(signum, frame):
            fired.append(old_proc.poll())

        signal.signal(signal.SIGTERM, handler)
        try:
            def send_signal_mid_stop():
                time.sleep(0.1)
                os.kill(os.getpid(), signal.SIGTERM)

            sender = threading.Thread(target=send_signal_mid_stop)
            sender.start()
            setter._stop_proc()
            sender.join(timeout=5)
            deadline = time.time() + 2
            while not fired and time.time() < deadline:
                time.sleep(0.01)

            self.assertTrue(fired, "SIGTERM sent mid-_stop_proc never reached the handler")
            self.assertIsNotNone(
                fired[0],
                "signal handler ran while the previous gpioset was still alive - "
                "a motor could have been left driven",
            )
            self.assertIsNone(setter.proc)
        finally:
            signal.signal(signal.SIGTERM, old_handler)
            if old_proc.poll() is None:
                os.killpg(old_proc.pid, signal.SIGKILL)
                old_proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
