"""A small MCP client (streamable HTTP) and a cached view of one server's tools.

Works with stateless servers (a single JSON-RPC POST per call) and sessioned
ones (an ``initialize`` handshake, then the ``Mcp-Session-Id`` header). The
session is set up lazily: when a request fails with a session complaint, the
client handshakes and retries once. Replies may be plain JSON or a one-event
``text/event-stream``.

Permissions: in ``read_only`` mode only tools the server marks with
``annotations.readOnlyHint: true`` are offered to the model. ``all`` offers
every tool the server lists.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp

log = logging.getLogger(__name__)
REFRESH_SECONDS = 300


class MCPError(Exception):
    pass


def endpoint_url(base: str) -> str:
    base = base.rstrip("/")
    parts = urlsplit(base)
    if parts.path and parts.path != "/":
        return base
    return urlunsplit((parts.scheme, parts.netloc, "/mcp", "", ""))


def _parse(body: str, content_type: str) -> dict[str, Any]:
    if "text/event-stream" in content_type:
        for line in body.splitlines():
            if line.startswith("data:"):
                data = json.loads(line[5:].strip())
                if "result" in data or "error" in data:
                    return data
        raise MCPError("no result in event stream")
    return json.loads(body)


class MCPClient:
    def __init__(self, url: str, token: str = "", timeout: int = 30) -> None:
        self.url = endpoint_url(url)
        self.headers = {"Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._id = 0
        self.session_id: str | None = None

    async def _send(self, payload: dict, headers: dict) -> tuple[int, str, str, str | None]:
        async with aiohttp.ClientSession(timeout=self.timeout) as s:
            async with s.post(self.url, json=payload, headers=headers) as r:
                return (r.status, await r.text(), r.headers.get("Content-Type", ""),
                        r.headers.get("Mcp-Session-Id"))

    async def initialize(self) -> None:
        self._id += 1
        status, body, ctype, sid = await self._send({
            "jsonrpc": "2.0", "id": self._id, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "mavis", "version": "0.1"}}}, dict(self.headers))
        if status != 200:
            raise MCPError(f"initialize HTTP {status}: {body[:200]}")
        self.session_id = sid
        if sid:
            # Sessioned servers expect this notification before other calls.
            h = dict(self.headers, **{"Mcp-Session-Id": sid})
            await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"}, h)

    async def request(self, method: str, params: dict, retry: bool = True) -> dict[str, Any]:
        self._id += 1
        headers = dict(self.headers)
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        status, body, ctype, _ = await self._send(
            {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}, headers)
        session_trouble = "session" in body[:400].lower() or (status == 404 and self.session_id)
        if retry and status != 200 and (session_trouble or status == 400):
            await self.initialize()
            return await self.request(method, params, retry=False)
        if status != 200:
            raise MCPError(f"{method} HTTP {status}: {body[:200]}")
        data = _parse(body, ctype)
        if "error" in data:
            raise MCPError(f"{method}: {data['error'].get('message', data['error'])}")
        return data.get("result") or {}


class MCPServer:
    """One configured server: cached tool list, permission filter, calls."""

    def __init__(self, conf: dict[str, Any]) -> None:
        self.conf = conf
        self.client = MCPClient(conf["url"], conf.get("token", ""), int(conf.get("timeout", 30)))
        self._tools: list[dict[str, Any]] = []
        self._at = 0.0

    async def tools(self, force: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if force or not self._tools or now - self._at > REFRESH_SECONDS:
            try:
                self._tools = (await self.client.request("tools/list", {})).get("tools") or []
            except Exception as e:  # noqa: BLE001
                log.warning("MCP %s: tools/list failed: %s", self.conf.get("name"), e)
                if force:
                    raise
            self._at = now
        return self._tools

    def allowed(self, tool: dict[str, Any]) -> bool:
        if self.conf.get("mode", "read_only") == "all":
            return True
        return bool((tool.get("annotations") or {}).get("readOnlyHint"))

    async def schemas(self) -> list[dict[str, Any]]:
        return [{"type": "function", "function": {
            "name": t["name"], "description": (t.get("description") or "")[:1000],
            "parameters": t.get("inputSchema") or {"type": "object", "properties": {}}}}
            for t in await self.tools() if t.get("name") and self.allowed(t)]

    async def names(self) -> set[str]:
        return {t["name"] for t in await self.tools() if t.get("name") and self.allowed(t)}

    def _coerce(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Small models often JSON-encode nested arguments; decode those."""
        tool = next((t for t in self._tools if t.get("name") == name), {})
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        for k, v in list(args.items()):
            want = (props.get(k) or {}).get("type")
            if isinstance(v, str) and want in ("array", "object"):
                try:
                    d = json.loads(v)
                except json.JSONDecodeError:
                    continue
                if isinstance(d, list if want == "array" else dict):
                    args[k] = d
        return args

    async def call(self, name: str, args: dict[str, Any]) -> str:
        res = await self.client.request("tools/call", {"name": name, "arguments": self._coerce(name, args)})
        text = "\n".join(b.get("text", "") for b in res.get("content") or [] if b.get("type") == "text")
        if res.get("isError") and not text:
            return f"The tool {name} reported an error."
        return text or "(no output)"

    async def test(self) -> dict[str, Any]:
        tools = await self.tools(force=True)
        offered = [t["name"] for t in tools if self.allowed(t)]
        return {"ok": True, "total": len(tools), "offered": len(offered), "names": offered[:40]}
