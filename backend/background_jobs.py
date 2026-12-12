"""Cross-worker deduplication for local monitoring, never for terminal input."""
import math
import time

from backend import agent_sessions as sessions


def run_due(name, interval, callback):
    sid = "monitor_" + name
    try:
        # The lock lives in the worker thread until callback finishes, even when
        # its awaiting HTTP service is cancelled during shutdown.
        with sessions.lock(sid, "monitor", blocking=False):
            state = sessions.load(sid, suffix=".monitor.json")
            now = time.monotonic()
            last = state.get("completed")
            boot = sessions.boot_id()
            if (state.get("boot") == boot and type(last) in (int, float)
                    and math.isfinite(last) and 0 <= now - last < interval):
                return False
            callback()
            sessions.save(sid, {"boot": boot, "completed": time.monotonic()}, suffix=".monitor.json")
            return True
    except BlockingIOError:
        return False
