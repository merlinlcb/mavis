"""What this machine can run (shown on the first setup step)."""

from __future__ import annotations

import os
import shutil

from . import config


def _meminfo() -> dict[str, int]:
    out = {}
    try:
        for line in open("/proc/meminfo"):
            k, v = line.split(":", 1)
            out[k] = int(v.split()[0])
    except OSError:
        pass
    return out


def _cgroup_limit_kb() -> int | None:
    try:
        v = open("/sys/fs/cgroup/memory.max").read().strip()
        return None if v == "max" else int(v) // 1024
    except (OSError, ValueError):
        return None


def _cpus() -> float:
    try:
        q, p = open("/sys/fs/cgroup/cpu.max").read().split()
        if q != "max":
            return round(int(q) / int(p), 1)
    except (OSError, ValueError):
        pass
    return float(len(os.sched_getaffinity(0)))


def report() -> dict:
    mem = _meminfo()
    total = mem.get("MemTotal", 0)
    limit = _cgroup_limit_kb()
    avail = min(mem.get("MemAvailable", 0), limit) if limit else mem.get("MemAvailable", 0)
    flags = ""
    model = ""
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("flags") and not flags:
                flags = line
            if line.startswith("model name") and not model:
                model = line.split(":", 1)[1].strip()
    except OSError:
        pass
    disk = shutil.disk_usage(config.DATA if config.DATA.exists() else "/")
    ram_gb = round((min(total, limit) if limit else total) / 1048576, 1)
    cpus = _cpus()
    tips = []
    if "avx2" not in flags:
        tips.append("This CPU has no AVX2: speech and the built-in model will be slow.")
    if ram_gb < 4:
        tips.append("Less than 4 GB of memory: use the 2B built-in model or a remote endpoint.")
    if cpus < 4:
        tips.append("Fewer than 4 CPUs: expect slow speech recognition; use tiny.en or base.en.")
    return {"cpu": model, "cpus": cpus, "avx2": "avx2" in flags, "avx512": "avx512f" in flags,
            "ram_gb": ram_gb, "ram_free_gb": round(avail / 1048576, 1),
            "disk_free_gb": round(disk.free / 1e9, 1), "tips": tips}
