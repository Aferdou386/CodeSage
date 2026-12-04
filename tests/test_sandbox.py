import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sandbox


class TestDockerSandbox(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # These tests require a working Docker engine.
        try:
            result = subprocess.run(
                ["docker", "info"],
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise unittest.SkipTest("Docker unavailable")

        if result.returncode != 0:
            raise unittest.SkipTest("Docker unavailable")

    def setUp(self):
        # Use a fresh workspace for each test.
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)

        self.workspace = root / "workspace"
        self.runs = root / ".sandbox_runs"

        self.workspace.mkdir()
        self.runs.mkdir()

        self.workspace_patch = patch.object(
            sandbox, "WORKSPACE_ROOT", self.workspace
        )
        self.runs_patch = patch.object(
            sandbox, "RUNS_ROOT", self.runs
        )

        self.workspace_patch.start()
        self.runs_patch.start()

    def tearDown(self):
        self.runs_patch.stop()
        self.workspace_patch.stop()
        self.temp.cleanup()

    def create_script(self, name, content):
        path = self.workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_python_execution(self):
        self.create_script("hello.py", "print(5 + 7)")

        result = sandbox.run_python_sandbox("hello.py")

        self.assertEqual(result.get("returncode"), 0)
        self.assertEqual(result.get("stdout", "").strip(), "12")

    def test_linux_environment(self):
        self.create_script(
            "environment.py",
            "import platform\nprint(platform.system())"
        )

        result = sandbox.run_python_sandbox("environment.py")

        self.assertEqual(result.get("returncode"), 0)
        self.assertEqual(result.get("stdout", "").strip(), "Linux")

    def test_disposable_workspace(self):
        self.create_script(
            "writer.py",
            "from pathlib import Path\n"
            "Path('/workspace/generated.txt').write_text('hello')"
        )

        result = sandbox.run_python_sandbox("writer.py")

        self.assertEqual(result.get("returncode"), 0)
        self.assertFalse(
            (self.workspace / "generated.txt").exists()
        )

    def test_timeout(self):
        self.create_script(
            "sleep.py",
            "import time\ntime.sleep(120)"
        )

        with patch.object(sandbox, "TIMEOUT_SECONDS", 3):
            result = sandbox.run_python_sandbox("sleep.py")

        self.assertIn("timed out", str(result).lower())

    def test_path_traversal(self):
        result = sandbox.run_python_sandbox("../outside.py")

        self.assertIn("error", result)

    def test_oversized_file(self):
        large_file = self.workspace / "large.bin"
        large_file.write_bytes(b"x" * (3 * 1024 * 1024))

        self.create_script("hello.py", "print('hello')")

        result = sandbox.run_python_sandbox("hello.py")

        self.assertIn("error", result)

    def test_network_isolation(self):
        self.create_script(
            "network.py",
            "import socket\n"
            "try:\n"
            "    s = socket.create_connection(('1.1.1.1', 443), 3)\n"
            "    s.close()\n"
            "    print('CONNECTED')\n"
            "except OSError:\n"
            "    print('BLOCKED')\n"
        )

        result = sandbox.run_python_sandbox("network.py")

        self.assertEqual(result.get("returncode"), 0)
        self.assertEqual(result.get("stdout", "").strip(), "BLOCKED")


if __name__ == "__main__":
    unittest.main()
