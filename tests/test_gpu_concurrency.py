import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from backend import gpu


class ConcurrentGpuTests(unittest.TestCase):
    def setUp(self):
        pool = ThreadPoolExecutor(max_workers=8)
        self.addCleanup(pool.shutdown)
        pool_patch = patch.object(gpu, "_pool", pool)
        pool_patch.start()
        self.addCleanup(pool_patch.stop)

    def test_concurrent_snapshots_share_probes_but_hosts_run_in_parallel(self):
        hosts = [{"name": addr, "addr": addr} for addr in ("gpu-a", "gpu-b")]
        started = {h["addr"]: threading.Event() for h in hosts}
        release = threading.Event()
        joined = threading.Event()
        schedule = gpu._schedule_probe
        scheduled = []
        lock = threading.Lock()

        def record_submission(addr, force):
            future = schedule(addr, force)
            with lock:
                scheduled.append(future)
                if len(scheduled) == 8:
                    joined.set()
            return future

        def sample(addr):
            started[addr].set()
            if not release.wait(5):
                raise TimeoutError("test did not release the probes")
            return None, "offline"

        with patch.dict(gpu._cache, clear=True), patch.object(gpu, "list_hosts", return_value=hosts), \
             patch.object(gpu, "_run", side_effect=sample) as run, \
             patch.object(gpu, "_schedule_probe", side_effect=record_submission), \
             ThreadPoolExecutor(max_workers=4) as clients:
            requests = [clients.submit(gpu.snapshot, force) for force in (False, True, False, True)]
            try:
                self.assertTrue(joined.wait(3))
                self.assertTrue(all(event.wait(1) for event in started.values()))
                self.assertEqual(len(set(scheduled)), 2)
            finally:
                release.set()
            for request in requests:
                rows = request.result(timeout=5)
                self.assertEqual([row["addr"] for row in rows], ["gpu-a", "gpu-b"])
                self.assertTrue(all(row["error"] == "offline" for row in rows))
            self.assertEqual(run.call_count, 2)
            gpu.probe("gpu-a")
            self.assertEqual(run.call_count, 2)
            gpu.probe("gpu-a", force=True)
            self.assertEqual(run.call_count, 3)

    def test_cache_lifetime_starts_when_a_slow_probe_finishes(self):
        clock = [10.]
        def slow_probe(addr):
            clock[0] += gpu.CACHE_TTL + 1
            return None, "unavailable"

        with patch.dict(gpu._cache, clear=True), patch.object(gpu, "time", Mock(wraps=gpu.time, monotonic=lambda: clock[0])), \
             patch.object(gpu, "_run", side_effect=slow_probe) as run:
            first = gpu.probe("slow")
            self.assertEqual(gpu.probe("slow"), first)
            self.assertEqual(run.call_count, 1)
            clock[0] += gpu.CACHE_TTL
            gpu.probe("slow")
            self.assertEqual(run.call_count, 2)

    def test_worker_exception_allows_retry(self):
        with patch.dict(gpu._cache, clear=True), patch.object(gpu, "_run", side_effect=[RuntimeError("failed"), (None, "offline")]):
            with self.assertRaises(RuntimeError):
                gpu.probe("node")
            self.assertEqual(gpu.probe("node")["error"], "offline")
