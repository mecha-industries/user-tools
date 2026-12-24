import http.server
import os
import re
import signal
import subprocess
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RUN_SH = REPO_ROOT / "scripts" / "run.sh"
TOOLS_DIR = REPO_ROOT / "scripts" / "tools" / "robot"

TOOL_NAMES = [
    "first-boot",
    "robot-info",
    "find-port",
    "find-cameras",
    "i2c-test",
    "imu-test",
    "gpio-test",
    "servo-test",
    "servo-calibrate",
    "wifi-update",
]

TOOL_FILES = {
    "first-boot": "first-boot.sh",
    "robot-info": "robot_info.py",
    "find-port": "find_port.py",
    "find-cameras": "find_cameras.py",
    "i2c-test": "i2c-test.sh",
    "imu-test": "imu-test.py",
    "gpio-test": "gpio-test.sh",
    "servo-test": "servo_test.py",
    "servo-calibrate": "servo_calibrate.py",
    "wifi-update": "wifi-update.sh",
}


class FakeOriginHandler(http.server.BaseHTTPRequestHandler):
    files = {}

    def do_GET(self):
        body = self.files.get(self.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


class FakeOriginServer:
    def __init__(self, files):
        handler = type("Handler", (FakeOriginHandler,), {"files": files})
        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def base_url(self):
        return "http://127.0.0.1:%d" % self.httpd.server_address[1]


def real_tool_files(ref="main"):
    files = {}
    for name, filename in TOOL_FILES.items():
        path = TOOLS_DIR / filename
        files["/%s/scripts/tools/robot/%s" % (ref, filename)] = path.read_bytes()
    return files


def run_sh_with(shell, args, base_url, ref="main", env_extra=None, stdin=subprocess.DEVNULL, timeout=15):
    env = dict(os.environ)
    env["MECHA10_TOOLS_BASE_URL"] = base_url
    env["MECHA10_TOOLS_REF"] = ref
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [shell, str(RUN_SH)] + args,
        env=env,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )


SHELLS = ["sh", "dash", "bash"]


def available_shells():
    found = []
    for shell in SHELLS:
        try:
            subprocess.run([shell, "-c", "true"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            found.append(shell)
        except (OSError, subprocess.CalledProcessError):
            continue
    return found


class RunShTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shells = available_shells()
        assert cls.shells, "need at least one of sh/dash/bash on PATH to test run.sh"

    def test_tool_list_matches_files_on_disk(self):
        on_disk = {
            p.name
            for p in TOOLS_DIR.iterdir()
            if p.is_file() and p.name != "camera-test.sh" and p.suffix in (".py", ".sh")
        }
        self.assertEqual(on_disk, set(TOOL_FILES.values()))
        script_text = RUN_SH.read_text()
        for name in TOOL_NAMES:
            self.assertIn(name, script_text)
        self.assertNotIn("camera-test", script_text)

    def test_no_args_and_list_print_list_and_exit_zero(self):
        with FakeOriginServer(real_tool_files()) as server:
            for shell in self.shells:
                for args in ([], ["list"]):
                    result = run_sh_with(shell, args, server.base_url)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    for name in TOOL_NAMES:
                        self.assertIn(name.encode(), result.stdout)

    def test_unknown_tool_name_exits_non_zero(self):
        with FakeOriginServer(real_tool_files()) as server:
            for shell in self.shells:
                result = run_sh_with(shell, ["not-a-real-tool"], server.base_url)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"unknown tool", result.stderr.lower())

    def test_hyphen_underscore_and_extension_variants_resolve(self):
        files = real_tool_files()
        with FakeOriginServer(files) as server:
            for shell in self.shells:
                for variant in ("robot-info", "robot_info", "robot_info.py", "robot-info.py"):
                    result = run_sh_with(shell, [variant, "--json"], server.base_url)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(b'"os"', result.stdout)

    def test_arguments_pass_through(self):
        files = real_tool_files()
        with FakeOriginServer(files) as server:
            for shell in self.shells:
                result = run_sh_with(shell, ["find-cameras", "--list"], server.base_url)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_exit_code_passes_through(self):
        marker = b"import sys\nsys.exit(42)\n"
        files = real_tool_files()
        files["/main/scripts/tools/robot/robot_info.py"] = marker
        with FakeOriginServer(files) as server:
            for shell in self.shells:
                result = run_sh_with(shell, ["robot-info"], server.base_url)
                self.assertEqual(result.returncode, 42)

    def test_download_failure_gives_clear_message(self):
        with FakeOriginServer({}) as server:
            for shell in self.shells:
                result = run_sh_with(shell, ["robot-info"], server.base_url)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"failed to download", result.stderr.lower())

    def test_empty_download_gives_clear_message(self):
        files = real_tool_files()
        files["/main/scripts/tools/robot/robot_info.py"] = b""
        with FakeOriginServer(files) as server:
            for shell in self.shells:
                result = run_sh_with(shell, ["robot-info"], server.base_url)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"empty", result.stderr.lower())

    def test_hostile_tool_names_rejected_without_building_url(self):
        with FakeOriginServer(real_tool_files()) as server:
            hostile_names = [
                "../../etc/passwd",
                "robot-info; rm -rf /",
                "robot-info$(id)",
                "http://evil.example/x",
                "robot-info/../../secret",
            ]
            for shell in self.shells:
                for name in hostile_names:
                    result = run_sh_with(shell, [name], server.base_url)
                    self.assertNotEqual(result.returncode, 0)

    def test_hostile_ref_rejected(self):
        with FakeOriginServer(real_tool_files()) as server:
            hostile_refs = ["main; rm -rf /", "$(id)", "main`id`", "../../etc"]
            for shell in self.shells:
                for ref in hostile_refs:
                    result = run_sh_with(shell, ["robot-info"], server.base_url, ref=ref)
                    self.assertNotEqual(result.returncode, 0)

    def test_cleanup_removes_tmp_dir_after_success(self):
        files = real_tool_files()
        marker = (
            b"import os, sys, pathlib\n"
            b"pathlib.Path(sys.argv[0]).resolve().parent.joinpath('MARKER').write_text('x')\n"
            b"print(sys.argv[0])\n"
        )
        files["/main/scripts/tools/robot/robot_info.py"] = marker
        with FakeOriginServer(files) as server:
            result = run_sh_with("sh", ["robot-info"], server.base_url)
            self.assertEqual(result.returncode, 0, result.stderr)
            tmp_path = Path(result.stdout.decode().strip())
            self.assertFalse(tmp_path.parent.exists())

    def test_cleanup_removes_tmp_dir_after_failure(self):
        files = real_tool_files()
        files["/main/scripts/tools/robot/robot_info.py"] = b"import sys\nprint(sys.argv[0])\nsys.exit(1)\n"
        with FakeOriginServer(files) as server:
            result = run_sh_with("sh", ["robot-info"], server.base_url)
            self.assertEqual(result.returncode, 1)
            tmp_path = Path(result.stdout.decode().strip())
            self.assertFalse(tmp_path.parent.exists())

MARKER_NAME = "CLEANUP_RAN"
HANDLER_EXIT_CODE = 77

PY_TOOL_KEYBOARDINTERRUPT = (
    b"import pathlib, signal, sys, time\n"
    b"print(sys.argv[0]); sys.stdout.flush()\n"
    b"def _h(signum, frame):\n"
    b"    raise KeyboardInterrupt\n"
    b"signal.signal(signal.SIGINT, _h)\n"
    b"try:\n"
    b"    time.sleep(30)\n"
    b"except KeyboardInterrupt:\n"
    b"    pathlib.Path(sys.argv[0]).resolve().parent.joinpath('%s').write_text('x')\n"
    b"    sys.exit(77)\n"
) % MARKER_NAME.encode()

BASH_TOOL_INT_TRAP = (
    b"#!/bin/bash\n"
    b"DIR=$(dirname \"$0\")\n"
    b"trap 'touch \"$DIR/%s\"; exit 77' INT\n"
    b'echo "$0"\n'
    b"sleep 30\n"
) % MARKER_NAME.encode()


class RunShProcessGroupSignalTests(unittest.TestCase):
    """Reproduces Ctrl+C the way a real terminal (or `curl | sh`) delivers it:
    a SIGINT sent to the whole foreground process group, not to a single pid
    with its own freshly-installed handler. A fake tool that installs its own
    handler before the real one would have a chance to run hides the bug that
    run.sh's `&` + `wait` previously had (the backgrounded child inherits an
    ignored SIGINT disposition it can never undo)."""

    @classmethod
    def setUpClass(cls):
        cls.shells = available_shells()
        assert cls.shells, "need at least one of sh/dash/bash on PATH to test run.sh"

    def _start_in_new_session(self, shell, tool, base_url, stdin=subprocess.DEVNULL):
        env = dict(os.environ)
        env["MECHA10_TOOLS_BASE_URL"] = base_url
        return subprocess.Popen(
            [shell, str(RUN_SH), tool],
            env=env,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

    # The marker file lives inside TMP_DIR, which run.sh's own EXIT trap
    # removes once the tool (and runner) are done -- so it can never be
    # observed to exist from outside after the fact. HANDLER_EXIT_CODE is a
    # value no raw signal-kill (128+n) or normal tool failure would produce by
    # accident, so matching it is proof the tool's own handler ran (and wrote
    # the marker, immediately before that same exit call) rather than the
    # process just being killed outright.
    def _assert_group_signal_stops_tool(self, shell, tool_file_bytes, sig):
        files = real_tool_files()
        files["/main/scripts/tools/robot/robot_info.py"] = tool_file_bytes
        with FakeOriginServer(files) as server:
            proc = self._start_in_new_session(shell, "robot-info", server.base_url)
            try:
                tmp_line = proc.stdout.readline()
                tmp_path = Path(tmp_line.decode().strip())
                time.sleep(0.5)
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, sig)
                proc.wait(timeout=10)
                self.assertEqual(
                    proc.returncode,
                    HANDLER_EXIT_CODE,
                    "tool's own cleanup/handler did not run before the runner exited "
                    "(stderr=%r)" % proc.stderr.read(),
                )
                self.assertFalse(tmp_path.parent.exists(), "temp dir was not removed")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_group_sigint_stops_python_tool_relying_on_keyboardinterrupt(self):
        for shell in self.shells:
            with self.subTest(shell=shell):
                self._assert_group_signal_stops_tool(
                    shell, PY_TOOL_KEYBOARDINTERRUPT, signal.SIGINT
                )

    def test_group_sigint_stops_bash_tool_with_int_trap(self):
        files = real_tool_files()
        files["/main/scripts/tools/robot/i2c-test.sh"] = BASH_TOOL_INT_TRAP
        for shell in self.shells:
            with self.subTest(shell=shell):
                with FakeOriginServer(files) as server:
                    proc = self._start_in_new_session(shell, "i2c-test", server.base_url)
                    try:
                        tmp_line = proc.stdout.readline()
                        tmp_path = Path(tmp_line.decode().strip())
                        time.sleep(0.5)
                        pgid = os.getpgid(proc.pid)
                        os.killpg(pgid, signal.SIGINT)
                        proc.wait(timeout=10)
                        self.assertEqual(
                            proc.returncode,
                            HANDLER_EXIT_CODE,
                            "bash tool's own INT trap did not run before the runner "
                            "exited (stderr=%r)" % proc.stderr.read(),
                        )
                        self.assertFalse(tmp_path.parent.exists(), "temp dir was not removed")
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait()

    def test_sigterm_sent_only_to_runner_eventually_cleans_up(self):
        # run.sh now runs the tool in the foreground (no `&`), which is what
        # fixes group-delivered Ctrl+C for every shell/tool combination (see
        # the group-SIGINT tests above). The known trade-off: a shell's trap
        # for a signal sent to *only* the runner's own pid (not the whole
        # process group a terminal would signal) does not preempt a blocking
        # foreground external command in dash or bash -- it is deferred until
        # that command returns control to the shell. forward_term still runs
        # at that point and tears things down; this test only pins "it is not
        # lost forever", not "it is instant", since the latter is not
        # achievable without reintroducing the `&` that breaks Ctrl+C.
        files = real_tool_files()
        files["/main/scripts/tools/robot/robot_info.py"] = (
            b"import pathlib, sys, time\n"
            b"print(sys.argv[0]); sys.stdout.flush()\n"
            b"for _ in range(20):\n"
            b"    time.sleep(0.2)\n"
        )
        for shell in self.shells:
            with self.subTest(shell=shell):
                with FakeOriginServer(files) as server:
                    proc = self._start_in_new_session(shell, "robot-info", server.base_url)
                    try:
                        tmp_line = proc.stdout.readline()
                        tmp_path = Path(tmp_line.decode().strip())
                        time.sleep(0.2)
                        proc.send_signal(signal.SIGTERM)
                        proc.wait(timeout=15)
                        self.assertFalse(
                            tmp_path.parent.exists(),
                            "temp dir survives after SIGTERM to the runner alone",
                        )
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait()


class RunShPtyInteractiveTests(unittest.TestCase):
    """run.sh itself can arrive piped over stdin (`curl ... | sh -s -- tool`),
    exactly like curl | sh, while the tool still needs a real interactive
    terminal for its own prompts. Exercised over a pty rather than pipes."""

    def test_interactive_tool_reads_from_tty_while_run_sh_is_piped_on_stdin(self):
        import pty

        files = real_tool_files()
        prompt_tool = (
            b"import sys\n"
            b"answer = input('Name? ')\n"
            b"print('HELLO ' + answer)\n"
        )
        files["/main/scripts/tools/robot/robot_info.py"] = prompt_tool
        with FakeOriginServer(files) as server:
            controller_fd, follower_fd = pty.openpty()
            follower_path = os.ttyname(follower_fd)

            def _make_follower_the_controlling_tty():
                os.setsid()
                ctty_fd = os.open(follower_path, os.O_RDWR)
                os.close(ctty_fd)

            try:
                script_bytes = RUN_SH.read_bytes()
                proc = subprocess.Popen(
                    ["sh", "-s", "--", "robot-info"],
                    env={**os.environ, "MECHA10_TOOLS_BASE_URL": server.base_url},
                    stdin=subprocess.PIPE,
                    stdout=follower_fd,
                    stderr=follower_fd,
                    preexec_fn=_make_follower_the_controlling_tty,
                )
                os.close(follower_fd)
                proc.stdin.write(script_bytes)
                proc.stdin.close()

                deadline = time.time() + 10
                buf = b""
                while b"Name?" not in buf and time.time() < deadline:
                    try:
                        buf += os.read(controller_fd, 4096)
                    except OSError:
                        break
                self.assertIn(b"Name?", buf)

                os.write(controller_fd, b"Robot\n")

                deadline = time.time() + 10
                while b"HELLO Robot" not in buf and time.time() < deadline:
                    try:
                        buf += os.read(controller_fd, 4096)
                    except OSError:
                        break
                self.assertIn(b"HELLO Robot", buf)
                proc.wait(timeout=10)
                self.assertEqual(proc.returncode, 0)
            finally:
                try:
                    os.close(controller_fd)
                except OSError:
                    pass


if __name__ == "__main__":
    unittest.main()
