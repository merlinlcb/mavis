"""Settings: one JSON file in the data directory, plus helpers for secrets."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import secrets
import threading
from pathlib import Path
from typing import Any

DATA = Path(os.environ.get("MAVIS_DATA", "/data"))
CONFIG_PATH = DATA / "config.json"
MASK = "********"

# Keys whose values are secrets: never sent back to the browser.
SECRET_KEYS = {"api_key", "token"}

DEFAULT_PERSONA = (
    "You are {name}, a helpful voice assistant. Your answers are spoken aloud, so "
    "keep them to one or two short sentences, with no lists, markdown or emoji. "
    "Use the tools you have when a question needs live information, and say so "
    "plainly when you cannot do something."
)

DEFAULTS: dict[str, Any] = {
    "setup": {"done": False, "step": 0},
    "auth": {"salt": "", "hash": ""},
    "assistant": {
        "name": "Mavis",
        "timezone": "",  # IANA name, e.g. Europe/Berlin; blank = the container's TZ
        "persona": DEFAULT_PERSONA,
        "history_turns": 6,
        "max_tool_rounds": 6,
        "max_tokens": 1024,
        "temperature": 0.6,
    },
    "llm": {
        # Tried in order; the first that answers wins. A failing endpoint
        # (connection refused, timeout, 5xx) passes the turn to the next one.
        "endpoints": [],
        "builtin": {"enabled": False, "model": "4b", "threads": 0, "ctx": 8192, "port": 8081},
    },
    "stt": {"model": "base.en", "language": "en", "compute_type": "int8", "beam_size": 1},
    "tts": {"voice": "", "speaker": 0, "length_scale": 1.0},
    "wake": {"model": "", "threshold": 0.5},
    "vad": {"threshold": 0.6, "silence_ms": 800, "max_seconds": 15, "no_speech_seconds": 6},
    "satellites": [],
    "integrations": {
        "homeassistant": {"enabled": False, "url": "", "token": "", "allow_control": False,
                          "domains": ["light", "switch", "fan", "cover", "climate", "media_player",
                                      "scene", "script", "lock", "sensor", "binary_sensor"]},
        "mcp": [],
    },
}

_lock = threading.Lock()


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict[str, Any]:
    with _lock:
        if CONFIG_PATH.exists():
            try:
                return _merge(DEFAULTS, json.loads(CONFIG_PATH.read_text()))
            except json.JSONDecodeError:
                pass
        return copy.deepcopy(DEFAULTS)


def save(cfg: dict[str, Any]) -> None:
    with _lock:
        DATA.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(CONFIG_PATH)


def masked(obj: Any) -> Any:
    """A copy safe to send to the browser: secrets replaced by MASK."""
    if isinstance(obj, dict):
        return {k: (MASK if k in SECRET_KEYS and v else masked(v))
                for k, v in obj.items() if k != "auth"}
    if isinstance(obj, list):
        return [masked(v) for v in obj]
    return obj


def unmask(new: Any, old: Any) -> Any:
    """Put back secrets the browser sent as MASK (meaning 'unchanged')."""
    if isinstance(new, dict):
        old = old if isinstance(old, dict) else {}
        return {k: (old.get(k, "") if k in SECRET_KEYS and v == MASK else unmask(v, old.get(k)))
                for k, v in new.items()}
    if isinstance(new, list):
        old = old if isinstance(old, list) else []
        out = []
        for i, v in enumerate(new):
            # Lists of named things (endpoints, servers): match by name first.
            match = None
            if isinstance(v, dict) and v.get("name"):
                match = next((o for o in old if isinstance(o, dict) and o.get("name") == v["name"]), None)
            if match is None and i < len(old):
                match = old[i]
            out.append(unmask(v, match))
        return out
    return new


def set_password(cfg: dict[str, Any], password: str) -> None:
    salt = secrets.token_hex(16)
    cfg["auth"] = {"salt": salt, "hash": _hash(password, salt)}


def check_password(cfg: dict[str, Any], password: str) -> bool:
    auth = cfg.get("auth") or {}
    if not auth.get("hash"):
        return False
    return hmac.compare_digest(auth["hash"], _hash(password, auth["salt"]))


def has_password(cfg: dict[str, Any]) -> bool:
    return bool((cfg.get("auth") or {}).get("hash"))


def _hash(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


def now(cfg: dict[str, Any]):
    """The current time in the assistant's timezone."""
    import datetime as dt
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    tz = cfg["assistant"].get("timezone") or os.environ.get("TZ") or ""
    try:
        return dt.datetime.now(ZoneInfo(tz)) if tz else dt.datetime.now().astimezone()
    except (ZoneInfoNotFoundError, ValueError):
        return dt.datetime.now().astimezone()


def path(*parts: str) -> Path:
    p = DATA.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p
