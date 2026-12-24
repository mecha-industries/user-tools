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

    def test_cleanup_removes_tmp_dir_after_sigint(self):
        files = real_tool_files()
        slow = (
            b"import signal, sys, time, pathlib\n"
            b"print(sys.argv[0]); sys.stdout.flush()\n"
            b"def h(signum, frame):\n"
            b"    sys.exit(130)\n"
            b"signal.signal(signal.SIGINT, h)\n"
            b"time.sleep(30)\n"
        )
        files["/main/scripts/tools/robot/robot_info.py"] = slow
        with FakeOriginServer(files) as server:
            proc = subprocess.Popen(
                ["sh", str(RUN_SH), "robot-info"],
                env={**os.environ, "MECHA10_TOOLS_BASE_URL": server.base_url},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            tmp_line = proc.stdout.readline()
            tmp_path = Path(tmp_line.decode().strip())
            time.sleep(0.5)
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=10)
            self.assertFalse(tmp_path.parent.exists())


if __name__ == "__main__":
    unittest.main()
