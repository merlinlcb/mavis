"""Tools the assistant can call: built-ins, Home Assistant (optional), MCP servers."""

from __future__ import annotations

import json
import logging
from typing import Any

from . import builtin, homeassistant
from .mcp import MCPServer

log = logging.getLogger(__name__)


class Toolbox:
    """Builds the tool list for a turn and dispatches calls by name."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.reload(cfg)

    def reload(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        builtin.CFG = cfg
        self.ha = homeassistant.HomeAssistant(cfg["integrations"]["homeassistant"])
        self.mcp = [MCPServer(s) for s in cfg["integrations"]["mcp"]
                    if s.get("enabled", True) and s.get("url")]

    async def schemas(self, small: bool = False) -> list[dict[str, Any]]:
        """Function schemas for this turn. A small model gets only built-ins and HA."""
        out = list(builtin.SCHEMAS)
        if self.ha.enabled:
            out += self.ha.schemas()
        if not small:
            for s in self.mcp:
                out += await s.schemas()
        return out

    async def call(self, name: str, arguments: str | None) -> str:
        try:
            args = json.loads(arguments) if arguments else {}
            if not isinstance(args, dict):
                args = {}
        except json.JSONDecodeError:
            args = {}
        try:
            if name in builtin.FUNCS:
                return await builtin.FUNCS[name](**args)
            if self.ha.enabled and name in self.ha.names():
                return await self.ha.call(name, args)
            for s in self.mcp:
                if name in await s.names():
                    return await s.call(name, args)
        except TypeError as e:
            return f"Bad arguments for {name}: {e}"
        except Exception as e:  # noqa: BLE001
            log.exception("tool %s failed", name)
            return f"The tool {name} failed: {e}"
        return f"There is no tool called {name}."
