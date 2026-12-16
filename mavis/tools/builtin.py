"""Tools that need nothing outside Mavis."""

from __future__ import annotations

from .. import config

CFG: dict = {}  # set by the Toolbox


async def get_time() -> str:
    now = config.now(CFG)
    return now.strftime("It is %-I:%M %p on %A, %B %-d, %Y (%Z).")


SCHEMAS = [
    {"type": "function", "function": {
        "name": "get_time", "description": "Get the current local date and time.",
        "parameters": {"type": "object", "properties": {}}}},
]
FUNCS = {"get_time": get_time}
