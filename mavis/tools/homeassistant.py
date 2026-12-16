"""Optional Home Assistant plugin over its REST API (long-lived access token).

Reading states is always allowed once configured. Changing anything
(call_service) is only offered when allow_control is switched on.
"""

from __future__ import annotations

from typing import Any

import aiohttp


class HomeAssistant:
    def __init__(self, conf: dict[str, Any]) -> None:
        self.conf = conf
        self.enabled = bool(conf.get("enabled") and conf.get("url") and conf.get("token"))
        self.domains = set(conf.get("domains") or [])

    def names(self) -> set[str]:
        n = {"ha_find"}
        if self.conf.get("allow_control"):
            n.add("ha_call_service")
        return n

    def schemas(self) -> list[dict[str, Any]]:
        out = [{"type": "function", "function": {
            "name": "ha_find",
            "description": "Look up smart-home devices and their current state. "
                           "Search by name or room, e.g. 'kitchen light' or 'temperature'.",
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string", "description": "Words to match in the name or entity id"},
                "domain": {"type": "string", "description": "Optional, e.g. light, sensor, switch"}},
                "required": ["query"]}}}]
        if self.conf.get("allow_control"):
            out.append({"type": "function", "function": {
                "name": "ha_call_service",
                "description": "Control a device, e.g. domain=light service=turn_on "
                               "entity_id=light.kitchen. Find the entity_id with ha_find first.",
                "parameters": {"type": "object", "properties": {
                    "domain": {"type": "string"}, "service": {"type": "string"},
                    "entity_id": {"type": "string"},
                    "data": {"type": "object", "description": "Extra service data, e.g. brightness_pct"}},
                    "required": ["domain", "service", "entity_id"]}}})
        return out

    async def _req(self, method: str, path: str, json: Any = None) -> Any:
        url = self.conf["url"].rstrip("/") + path
        headers = {"Authorization": f"Bearer {self.conf['token']}"}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
            async with s.request(method, url, headers=headers, json=json) as r:
                if r.status >= 400:
                    raise RuntimeError(f"Home Assistant HTTP {r.status}: {(await r.text())[:200]}")
                return await r.json(content_type=None)

    async def test(self) -> dict[str, Any]:
        msg = await self._req("GET", "/api/")
        states = await self._req("GET", "/api/states")
        return {"ok": True, "message": msg.get("message"), "entities": len(states),
                "offered": sum(1 for s in states if s["entity_id"].split(".")[0] in self.domains)}

    async def call(self, name: str, args: dict[str, Any]) -> str:
        if name == "ha_find":
            return await self._find(str(args.get("query", "")), args.get("domain"))
        if name == "ha_call_service" and self.conf.get("allow_control"):
            domain, service, eid = args.get("domain"), args.get("service"), args.get("entity_id")
            if not (domain and service and eid):
                return "Need domain, service and entity_id."
            if eid.split(".")[0] not in self.domains:
                return f"{eid} is not in a domain Mavis may control."
            data = dict(args.get("data") or {}, entity_id=eid)
            await self._req("POST", f"/api/services/{domain}/{service}", data)
            return f"Done: {domain}.{service} on {eid}."
        return f"{name} is not allowed."

    async def _find(self, query: str, domain: str | None) -> str:
        states = await self._req("GET", "/api/states")
        words = [w for w in query.lower().split() if w]
        hits = []
        for s in states:
            eid = s["entity_id"]
            dom = eid.split(".")[0]
            if dom not in self.domains or (domain and dom != domain):
                continue
            name = (s.get("attributes") or {}).get("friendly_name") or eid
            hay = f"{eid} {name}".lower()
            if all(w in hay for w in words):
                unit = (s.get("attributes") or {}).get("unit_of_measurement") or ""
                hits.append(f"{name} ({eid}): {s['state']}{' ' + unit if unit else ''}")
        if not hits:
            return f"No devices match '{query}'."
        more = f" (+{len(hits) - 15} more)" if len(hits) > 15 else ""
        return "\n".join(hits[:15]) + more
