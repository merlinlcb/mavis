"""OpenAI-compatible chat endpoints, tried in order until one answers."""

from __future__ import annotations

import logging
import time
from typing import Any

import aiohttp

log = logging.getLogger(__name__)


class LLMError(Exception):
    pass


def chain(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """The endpoints to try, in order, with the built-in model (if on) last."""
    eps = [e for e in cfg["llm"]["endpoints"] if e.get("enabled", True) and e.get("url")]
    b = cfg["llm"]["builtin"]
    if b.get("enabled"):
        eps.append({"name": "built-in", "url": f"http://127.0.0.1:{b['port']}/v1",
                    "model": "openset-llm", "api_key": "", "timeout": 300,
                    "result_chars": 1500, "small": True})
    return eps


def _url(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if not base.endswith("/v1"):
        base += "/v1"
    return base + "/chat/completions"


async def complete(ep: dict[str, Any], messages: list[dict], tools: list[dict] | None,
                   max_tokens: int = 1024, temperature: float = 0.6) -> dict[str, Any]:
    """One chat completion against one endpoint. Returns the assistant message."""
    body: dict[str, Any] = {"model": ep.get("model") or "default", "messages": messages,
                            "max_tokens": max_tokens, "temperature": temperature}
    if tools:
        body["tools"] = tools
    headers = {"Content-Type": "application/json"}
    if ep.get("api_key"):
        headers["Authorization"] = f"Bearer {ep['api_key']}"
    timeout = aiohttp.ClientTimeout(total=float(ep.get("timeout") or 120))
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.post(_url(ep["url"]), json=body, headers=headers) as r:
            text = await r.text()
            if r.status != 200:
                raise LLMError(f"HTTP {r.status}: {text[:200]}")
    import json
    try:
        data = json.loads(text)
        return data["choices"][0]["message"]
    except (ValueError, KeyError, IndexError) as e:
        raise LLMError(f"unexpected reply: {text[:200]}") from e


async def list_models(ep: dict[str, Any]) -> list[str]:
    url = _url(ep["url"]).rsplit("/chat/completions", 1)[0] + "/models"
    headers = {"Authorization": f"Bearer {ep['api_key']}"} if ep.get("api_key") else {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.get(url, headers=headers) as r:
            if r.status != 200:
                raise LLMError(f"HTTP {r.status}")
            data = await r.json(content_type=None)
    return [m.get("id", "") for m in data.get("data", [])]


TEST_TOOL = {"type": "function", "function": {
    "name": "get_time", "description": "Get the current local time.",
    "parameters": {"type": "object", "properties": {}}}}


async def test_endpoint(ep: dict[str, Any]) -> dict[str, Any]:
    """Check an endpoint answers and can call a tool."""
    t0 = time.monotonic()
    out: dict[str, Any] = {"ok": False}
    try:
        out["models"] = await list_models(ep)
    except Exception as e:  # noqa: BLE001
        out["models_error"] = str(e)
    try:
        msg = await complete(ep, [{"role": "user", "content": "What time is it? Use the tool."}],
                             [TEST_TOOL], max_tokens=1024)
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
        return out
    out["seconds"] = round(time.monotonic() - t0, 1)
    calls = msg.get("tool_calls") or []
    out["tool_call"] = bool(calls and calls[0].get("function", {}).get("name") == "get_time")
    out["reply"] = (msg.get("content") or "")[:300]
    out["ok"] = True
    return out
