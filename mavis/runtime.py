"""Holds the live settings and the running parts, and re-applies settings."""

from __future__ import annotations

import logging

from . import config
from .agent import Agent
from .builtin_llm import builtin
from .satellites import Satellites

log = logging.getLogger(__name__)


class Runtime:
    def __init__(self) -> None:
        self.cfg = config.load()
        self.agent = Agent(self.cfg)
        self.sats = Satellites(self)
        self._sat_key = None

    async def apply(self) -> None:
        """Bring running parts in line with self.cfg after a settings change."""
        self.agent.reload(self.cfg)
        await builtin.apply(self.cfg)
        key = repr(self.cfg["satellites"])
        if key != self._sat_key:
            self._sat_key = key
            await self.sats.reload()

    async def stop(self) -> None:
        for s in self.sats.items:
            await s.stop()
        await builtin.stop()
