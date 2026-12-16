"""The conversation loop: persona + history + tool rounds over the endpoint chain."""

from __future__ import annotations

import logging
import re
import time
from collections import defaultdict, deque
from typing import Any

from . import config, llm
from .tools import Toolbox

log = logging.getLogger(__name__)

_THINK = re.compile(r"<think>.*?</think>", re.S)
_MD = re.compile(r"[*_`#>]+")


def speakable(text: str) -> str:
    text = _THINK.sub("", text or "")
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # links -> their text
    text = _MD.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


class Agent:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.toolbox = Toolbox(cfg)
        self.history: dict[str, deque] = defaultdict(lambda: deque(maxlen=40))
        self.last: dict[str, Any] = {}

    def reload(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.toolbox.reload(cfg)

    def system_prompt(self, small: bool) -> str:
        a = self.cfg["assistant"]
        p = a["persona"].replace("{name}", a["name"])
        p += "\n\n" + config.now(self.cfg).strftime("Current local time: %A %Y-%m-%d %H:%M (%Z).")
        if small:
            p += " You are running as the small backup model, so keep answers especially short."
        return p

    async def ask(self, text: str, conversation_id: str = "default") -> dict[str, Any]:
        """Answer one utterance. Returns {text, endpoint, seconds, tools}."""
        a = self.cfg["assistant"]
        t0 = time.monotonic()
        hist = list(self.history[conversation_id])[-2 * int(a["history_turns"]):]
        errors: list[str] = []
        for ep in llm.chain(self.cfg):
            small = bool(ep.get("small"))
            messages = [{"role": "system", "content": self.system_prompt(small)}, *hist,
                        {"role": "user", "content": text}]
            used: list[str] = []
            try:
                reply = await self._loop(ep, messages, small, used)
            except Exception as e:  # noqa: BLE001
                log.warning("endpoint %s failed: %s", ep.get("name") or ep["url"], e)
                errors.append(f"{ep.get('name') or ep['url']}: {e}")
                if used:  # something already ran: don't repeat it on another model
                    reply = "Sorry, I lost my connection to the model partway through that."
                else:
                    continue
            self.history[conversation_id].extend(
                [{"role": "user", "content": text}, {"role": "assistant", "content": reply}])
            self.last = {"text": text, "reply": reply, "endpoint": ep.get("name") or ep["url"],
                         "seconds": round(time.monotonic() - t0, 1), "tools": used, "errors": errors}
            return self.last
        msg = ("I can't reach a language model right now." if errors
               else "No language model is set up yet. Open the Mavis setup page to add one.")
        self.last = {"text": text, "reply": msg, "endpoint": None, "errors": errors,
                     "seconds": round(time.monotonic() - t0, 1), "tools": []}
        return self.last

    async def _loop(self, ep: dict, messages: list[dict], small: bool, used: list[str]) -> str:
        a = self.cfg["assistant"]
        tools = await self.toolbox.schemas(small=small)
        cap = int(ep.get("result_chars") or 0)
        for _ in range(int(a["max_tool_rounds"]) + 1):
            msg = await llm.complete(ep, messages, tools or None,
                                     max_tokens=int(a["max_tokens"]), temperature=float(a["temperature"]))
            calls = msg.get("tool_calls") or []
            if not calls:
                return speakable(msg.get("content") or "") or "Sorry, I have no answer for that."
            messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            for c in calls:
                fn = c.get("function") or {}
                name = fn.get("name", "")
                used.append(name)
                result = await self.toolbox.call(name, fn.get("arguments"))
                if cap and len(result) > cap:
                    result = result[:cap] + " ...(cut)"
                messages.append({"role": "tool", "tool_call_id": c.get("id", name), "content": result})
        return "That took too many steps, so I stopped."
