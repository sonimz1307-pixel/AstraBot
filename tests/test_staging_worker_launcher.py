import os
from pathlib import Path
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKERS = (
    "worker_chat.py",
    "worker_workspace_media.py",
    "worker_gen.py",
    "worker_workspace_image.py",
    "worker_switchx.py",
)

FAKE_WORKER = """
import os
from pathlib import Path
import signal

marker = Path(__file__)

def stop(signum, frame):
    marker.with_suffix(".stopped").touch()
    raise SystemExit(0)

signal.signal(signal.SIGTERM, stop)
marker.with_suffix(".pid").write_text(str(os.getpid()))
while True:
    signal.pause()
"""


class StagingWorkerLauncherTests(unittest.TestCase):
    def setUp(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.project = Path(project.name)
        self.launcher = self.project / "scripts" / "start_staging_worker.sh"
        self.launcher.parent.mkdir()
        shutil.copyfile(ROOT / "scripts" / self.launcher.name, self.launcher)
        for worker in WORKERS:
            (self.project / worker).write_text(FAKE_WORKER, encoding="utf-8")
        self.env = {
            **os.environ,
            "REDIS_URL": "redis://:fixture-secret@redis-stage:6379/0",
            "NABEX_STAGING_REDIS_HOST": "redis-stage",
            "SUPABASE_URL": "https://supabase-stage.example.test",
            "NABEX_STAGING_SUPABASE_HOST": "supabase-stage.example.test",
        }

    def launch_workers(self):
        process = subprocess.Popen(
            ["bash", self.launcher], cwd=self.project, env=self.env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop_if_running, process)
        markers = [self.project / worker.replace(".py", ".pid") for worker in WORKERS]
        deadline = time.monotonic() + 10
        while not all(marker.exists() and marker.stat().st_size for marker in markers):
            self.assertIsNone(process.poll(), "Launcher exited before starting all four workers")
            self.assertLess(time.monotonic(), deadline, "Workers did not start in time")
            time.sleep(0.02)
        return process, {worker: int(marker.read_text()) for worker, marker in zip(WORKERS, markers)}

    def stop_if_running(self, process):
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)

    def assert_stopped(self, workers):
        for worker in workers:
            self.assertTrue((self.project / worker.replace(".py", ".stopped")).exists(), worker)

    def test_requires_matching_staging_redis_without_logging_credentials(self):
        for expected_host in ("", "redis-production"):
            with self.subTest(expected_host=expected_host):
                result = subprocess.run(
                    ["bash", self.launcher], cwd=self.project, timeout=10,
                    env={**self.env, "NABEX_STAGING_REDIS_HOST": expected_host},
                    capture_output=True, text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("NABEX_STAGING_REDIS_HOST", result.stderr)
                self.assertNotIn("fixture-secret", result.stderr + result.stdout)
                self.assertEqual(list(self.project.glob("*.pid")), [])

    def test_requires_matching_staging_supabase_without_starting_workers(self):
        for expected_host in ("", "supabase-production"):
            with self.subTest(expected_host=expected_host):
                result = subprocess.run(
                    ["bash", self.launcher], cwd=self.project, timeout=10,
                    env={**self.env, "NABEX_STAGING_SUPABASE_HOST": expected_host},
                    capture_output=True, text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("NABEX_STAGING_SUPABASE_HOST", result.stderr)
                self.assertNotIn("fixture-secret", result.stderr + result.stdout)
                self.assertEqual(list(self.project.glob("*.pid")), [])

    def test_sigterm_stops_all_workers(self):
        process, _ = self.launch_workers()
        process.terminate()
        self.assertEqual(process.wait(timeout=10), 143)
        self.assert_stopped(WORKERS)

    def test_crashed_worker_stops_the_remaining_processes(self):
        process, pids = self.launch_workers()
        crashed = "worker_workspace_image.py"
        os.kill(pids[crashed], signal.SIGKILL)
        self.assertEqual(process.wait(timeout=10), 137)
        self.assert_stopped(worker for worker in WORKERS if worker != crashed)
