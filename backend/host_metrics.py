"""Read-only counters for the selected Linux host. All byte counters are cumulative."""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path


def snapshot(include_gpu=False):
    def lines(path):
        try:
            return Path(path).read_text().splitlines()
        except OSError:
            return []

    cpu = next((line.split()[1:9] for line in lines("/proc/stat") if line.startswith("cpu ")), [])
    ticks = [int(n) for n in cpu]
    mem = {p[0].rstrip(":"): int(p[1]) * 1024 for line in lines("/proc/meminfo") if len(p := line.split()) >= 2}
    net_rx = net_tx = 0
    for line in lines("/proc/net/dev"):
        name, sep, counters = line.partition(":")
        if sep and name.strip() != "lo":
            parts = counters.split()
            net_rx += int(parts[0])
            net_tx += int(parts[8])
    disk = shutil.disk_usage("/")
    data = {"host": os.uname().nodename, "os": os.uname().sysname, "cores": os.cpu_count(),
            "time": time.time(), "cpu_ticks": sum(ticks), "idle_ticks": sum(ticks[3:5]),
            "memory_total": mem.get("MemTotal"), "memory_available": mem.get("MemAvailable"),
            "rx": net_rx, "tx": net_tx, "disk_total": disk.total, "disk_used": disk.used, "disk_available": disk.free}
    if include_gpu:
        cards = []
        cmd = ["nvidia-smi","--query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw","--format=csv,noheader,nounits"]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=True)
            import csv
            def number(s):
                try:
                    return float(s.strip())
                except ValueError:
                    return None
            for idx, name, util, used, total, temp, power in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
                used, total = number(used), number(total)
                cards.append({"index":idx, "name":name, "util":number(util), "mem_used":used, "mem_total":total,
                              "mem_pct":100*used/total if used is not None and total else None,
                              "temp":number(temp), "power":number(power)})
            data["gpu"] = {"hosts":[{"ok":True,"name":data["host"],"gpus":cards}]}
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            data["gpu"] = {"hosts":[{"ok":False,"name":data["host"],"error":str(exc)}]}
    return data


if __name__ == "__main__":
    print(json.dumps(snapshot(include_gpu=True)))
