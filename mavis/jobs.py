"""Background jobs (downloads, installs) that the web UI can watch."""

from __future__ import annotations

import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable


class Jobs:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _new(self, title: str) -> dict[str, Any]:
        job = {"id": uuid.uuid4().hex[:10], "title": title, "state": "running",
               "progress": None, "log": [], "started": time.time()}
        with self._lock:
            self.items[job["id"]] = job
            # keep the list short
            for old in sorted(self.items.values(), key=lambda j: j["started"])[:-20]:
                self.items.pop(old["id"], None)
        return job

    def get(self, job_id: str) -> dict[str, Any] | None:
        return self.items.get(job_id)

    def active(self) -> list[dict[str, Any]]:
        return [j for j in self.items.values() if j["state"] == "running"]

    def _thread(self, job: dict, fn: Callable[[dict], None]) -> str:
        def run() -> None:
            try:
                fn(job)
                job["state"] = "done"
            except Exception as e:  # noqa: BLE001
                job["log"].append(f"ERROR: {e}")
                job["state"] = "failed"
        threading.Thread(target=run, daemon=True).start()
        return job["id"]

    def run_func(self, title: str, fn: Callable[[], Any]) -> str:
        job = self._new(title)
        return self._thread(job, lambda j: j["log"].append(str(fn() or "done")))

    def run_command(self, title: str, argv: list[str]) -> str:
        job = self._new(title)

        def go(j: dict) -> None:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, text=True, bufsize=1)
            for line in p.stdout:  # type: ignore[union-attr]
                for part in line.rstrip("\n").split("\r"):
                    if part.strip():
                        j["log"] = (j["log"] + [part.strip()])[-200:]
            if p.wait() != 0:
                raise RuntimeError(f"exit code {p.returncode}")
        return self._thread(job, go)

    def download(self, title: str, files: list[tuple[str, Path]]) -> str:
        """Fetch (url, destination) pairs; each lands under a .part name first."""
        job = self._new(title)

        def go(j: dict) -> None:
            total = len(files)
            for i, (url, dest) in enumerate(files):
                j["log"].append(f"{dest.name} ...")
                part = dest.with_name(dest.name + ".part")
                req = urllib.request.Request(url, headers={"User-Agent": "mavis/0.1"})
                with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
                    size = int(r.headers.get("Content-Length") or 0)
                    got = 0
                    while chunk := r.read(1 << 16):
                        f.write(chunk)
                        got += len(chunk)
                        if size:
                            j["progress"] = round(100 * (i + got / size) / total)
                part.replace(dest)
            j["progress"] = 100
        return self._thread(job, go)


jobs = Jobs()
