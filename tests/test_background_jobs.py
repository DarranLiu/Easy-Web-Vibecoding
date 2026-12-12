import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from backend import agent_sessions, background_jobs, config, main


class BackgroundJobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        p = patch.object(config, "AGENT_RUNTIME_DIR", Path(temp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_cooldown_is_shared_and_expired_jobs_run_again(self):
        callback = Mock()
        self.assertTrue(background_jobs.run_due("test", 5, callback))
        self.assertFalse(background_jobs.run_due("test", 5, callback))
        self.assertTrue(background_jobs.run_due("test", 0, callback))
        self.assertEqual(callback.call_count, 2)

    def test_concurrent_worker_does_not_duplicate_the_scan(self):
        entered, release = threading.Event(), threading.Event()
        def slow():
            entered.set()
            self.assertTrue(release.wait(3))
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(background_jobs.run_due, "test", 5, slow)
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(pool.submit(background_jobs.run_due, "test", 5, Mock()).result(2))
            finally:
                release.set()
            self.assertTrue(first.result(2))

    def test_failed_job_releases_lock_and_does_not_claim_success(self):
        with self.assertRaises(RuntimeError):
            background_jobs.run_due("test", 5, Mock(side_effect=RuntimeError("failed")))
        self.assertTrue(background_jobs.run_due("test", 5, Mock()))

    def test_reboot_future_or_corrupt_timestamp_cannot_disable_monitoring(self):
        for state in ({"boot": "previous", "completed": time.monotonic()},
                      {"boot": agent_sessions.boot_id(), "completed": time.monotonic() + 100},
                      {"boot": agent_sessions.boot_id(), "completed": float("nan")},
                      {"boot": agent_sessions.boot_id(), "completed": "invalid"}):
            with self.subTest(state=state):
                agent_sessions.save("monitor_test", state, suffix=".monitor.json")
                self.assertTrue(background_jobs.run_due("test", 5, Mock()))

    def test_different_jobs_do_not_share_cooldown(self):
        self.assertTrue(background_jobs.run_due("one", 5, Mock()))
        self.assertTrue(background_jobs.run_due("two", 5, Mock()))


class NonblockingLaunchTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_service_keeps_job_lock_until_worker_thread_finishes(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        def job():
            entered.set()
            release.wait(3)
        def run():
            try:
                return background_jobs.run_due("cancel", 5, job)
            finally:
                finished.set()
        with tempfile.TemporaryDirectory() as root, patch.object(config, "AGENT_RUNTIME_DIR", Path(root)):
            task = asyncio.create_task(asyncio.to_thread(run))
            try:
                for _ in range(100):
                    if entered.is_set(): break
                    await asyncio.sleep(.005)
                self.assertTrue(entered.is_set())
                task.cancel()
                with self.assertRaises(asyncio.CancelledError): await task
                self.assertFalse(await asyncio.to_thread(background_jobs.run_due, "cancel", 5, Mock()))
            finally:
                release.set()
                self.assertTrue(await asyncio.to_thread(finished.wait, 3))
            self.assertFalse(background_jobs.run_due("cancel", 5, Mock()))

    async def test_launch_work_does_not_block_other_connections(self):
        entered, release = threading.Event(), threading.Event()
        def launch(body):
            entered.set()
            if not release.wait(3):
                raise RuntimeError("Event loop blocked by launch")
            return body
        with patch.object(main, "_create_session", side_effect=launch):
            task = asyncio.create_task(main.create_session(Mock(json=AsyncMock(return_value={"type": "shell"}))))
            try:
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.005)
                self.assertTrue(entered.is_set())
            finally:
                release.set()
            self.assertEqual(await task, {"type": "shell"})
