"""The optional built-in model: openset-llm (MIT) serving a ternary Bonsai model
on the CPU, for people without a GPU server. The engine is copied into the
image from the openset-llm release image; the weights are fetched from
Hugging Face into /data only when the user picks one in the setup."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from pathlib import Path
from typing import Any

import aiohttp

from . import config
from .jobs import jobs

log = logging.getLogger(__name__)

HOME = Path(os.environ.get("OPENSET_LLM_HOME", "/opt/openset-llm"))
MODELS = {
    "2b": {"label": "2B", "ram_gb": 2, "disk_gb": 1, "note": "tiny; chat and simple tool calls"},
    "4b": {"label": "4B", "ram_gb": 4, "disk_gb": 3, "note": "good small default"},
    "9b": {"label": "9B", "ram_gb": 4, "disk_gb": 6, "note": "best tool use on CPU; slower to read long prompts"},
}


def available() -> bool:
    return (HOME / "app" / "serve").exists()


def model_dir() -> Path:
    return config.path("models", "openset")


def installed() -> list[str]:
    d = model_dir()
    return [m for m in MODELS if any((d / m).glob("*.gguf"))]


def link_dirs() -> None:
    """Keep the engine's models/ and state/ on the data volume."""
    if not available():
        return
    for name, target in (("models", model_dir()), ("state", config.path("openset-state"))):
        link = HOME / name
        if link.is_symlink() and link.resolve() == target.resolve():
            continue
        if link.is_dir() and not link.is_symlink():
            shutil.rmtree(link)
        elif link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(target)


class BuiltinLLM:
    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None
        self.model = ""
        self._log_task: asyncio.Task | None = None
        self.tail: list[str] = []

    def install(self, model: str) -> str:
        if model not in MODELS:
            raise ValueError("unknown model")
        link_dirs()
        return jobs.run_command(f"Download built-in model {model}",
                                [str(HOME / "app" / "install.sh"), "--model-only", "--model", model])

    async def apply(self, cfg: dict[str, Any]) -> None:
        """Start, restart or stop the server to match the settings."""
        b = cfg["llm"]["builtin"]
        want = b.get("enabled") and available() and b["model"] in installed()
        if self.proc and self.proc.returncode is None:
            if want and self.model == b["model"]:
                return
            await self.stop()
        if not want:
            return
        link_dirs()
        args = [str(HOME / "app" / "serve"), "--host", "127.0.0.1", "--port", str(b["port"]),
                "--model", b["model"], "--ctx", str(b["ctx"]), "--no-webui"]
        if int(b.get("threads") or 0) > 0:
            args += ["--threads", str(b["threads"])]
        log.info("starting built-in model: %s", " ".join(args))
        self.proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        self.model = b["model"]
        self._log_task = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        assert self.proc and self.proc.stdout
        async for line in self.proc.stdout:
            self.tail = (self.tail + [line.decode(errors="replace").rstrip()])[-50:]

    async def stop(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 15)
            except TimeoutError:
                self.proc.kill()
        self.proc = None

    async def status(self, cfg: dict[str, Any]) -> dict[str, Any]:
        b = cfg["llm"]["builtin"]
        st: dict[str, Any] = {"available": available(), "installed": installed(),
                              "enabled": b.get("enabled"), "running": False, "ready": False}
        if self.proc and self.proc.returncode is None:
            st["running"] = True
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as s:
                    async with s.get(f"http://127.0.0.1:{b['port']}/health") as r:
                        st["ready"] = r.status == 200
            except Exception:  # noqa: BLE001
                pass
        elif self.proc:
            st["exit_code"] = self.proc.returncode
        st["log"] = self.tail[-8:]
        return st


builtin = BuiltinLLM()
