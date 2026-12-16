"""HTTP API and web UI: setup wizard, settings, voice upload, talk test."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, config, hardware, llm, satellites, speech
from .builtin_llm import MODELS as BUILTIN_MODELS
from .builtin_llm import builtin
from .jobs import jobs
from .tools.homeassistant import HomeAssistant
from .tools.mcp import MCPServer

WEB = Path(__file__).parent / "web"
SECTIONS = {"assistant", "llm", "stt", "tts", "wake", "vad", "satellites", "integrations", "setup"}
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def create_app(rt) -> FastAPI:
    """rt is the runtime (mavis.runtime.Runtime): cfg, agent, sats."""
    app = FastAPI(title="Mavis", docs_url=None, redoc_url=None)
    sessions: dict[str, float] = {}

    def authed(req: Request) -> bool:
        tok = req.cookies.get("mavis")
        return bool(tok and sessions.get(tok, 0) > time.time())

    @app.middleware("http")
    async def guard(req: Request, call_next):
        p = req.url.path
        open_paths = p.startswith("/static/") or p in ("/login", "/api/login", "/api/health")
        if not config.has_password(rt.cfg):
            # First run: only the welcome step (set a password) is reachable.
            open_paths = open_paths or p in ("/", "/api/first-run", "/api/hardware")
        if not open_paths and not authed(req):
            if p.startswith("/api/"):
                return JSONResponse({"error": "login required"}, status_code=401)
            return RedirectResponse("/login")
        return await call_next(req)

    # ------------------------------------------------------------ pages

    @app.get("/")
    async def index():
        return FileResponse(WEB / "index.html")

    @app.get("/login")
    async def login_page():
        if not config.has_password(rt.cfg):
            return RedirectResponse("/")
        return FileResponse(WEB / "login.html")

    app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")

    # ------------------------------------------------------------ auth

    def _session_response(data: dict) -> JSONResponse:
        tok = secrets.token_urlsafe(32)
        sessions[tok] = time.time() + 7 * 86400
        r = JSONResponse(data)
        r.set_cookie("mavis", tok, httponly=True, samesite="strict", max_age=7 * 86400)
        return r

    @app.post("/api/first-run")
    async def first_run(req: Request):
        if config.has_password(rt.cfg):
            raise HTTPException(403, "already set up")
        body = await req.json()
        pw = str(body.get("password", ""))
        if len(pw) < 8:
            raise HTTPException(400, "Use at least 8 characters.")
        config.set_password(rt.cfg, pw)
        rt.cfg["setup"]["step"] = max(rt.cfg["setup"]["step"], 1)
        config.save(rt.cfg)
        return _session_response({"ok": True})

    @app.post("/api/login")
    async def login(req: Request):
        body = await req.json()
        await asyncio.sleep(0.5)  # slow down guessing
        if not config.check_password(rt.cfg, str(body.get("password", ""))):
            raise HTTPException(401, "Wrong password.")
        return _session_response({"ok": True})

    @app.post("/api/logout")
    async def logout(req: Request):
        sessions.pop(req.cookies.get("mavis", ""), None)
        return {"ok": True}

    @app.post("/api/password")
    async def change_password(req: Request):
        body = await req.json()
        if not config.check_password(rt.cfg, str(body.get("old", ""))):
            raise HTTPException(401, "Current password is wrong.")
        if len(str(body.get("new", ""))) < 8:
            raise HTTPException(400, "Use at least 8 characters.")
        config.set_password(rt.cfg, body["new"])
        config.save(rt.cfg)
        return {"ok": True}

    # ------------------------------------------------------------ state

    @app.get("/api/health")
    async def health():
        return {"ok": True, "version": __version__, "has_password": config.has_password(rt.cfg)}

    @app.get("/api/hardware")
    async def hw():
        return hardware.report()

    @app.get("/api/state")
    async def state():
        cfg = rt.cfg
        return {
            "version": __version__,
            "config": config.masked(cfg),
            "has_password": config.has_password(cfg),
            "hardware": hardware.report(),
            "builtin": await builtin.status(cfg),
            "builtin_models": BUILTIN_MODELS,
            "stt": {"installed": speech.stt.installed(), "models": speech.WHISPER_MODELS},
            "voices": speech.tts.voices(),
            "wake": {"installed": speech.wake_models(), "pretrained": list(speech.OWW_PRETRAINED),
                     "support_ready": all((speech.wake_dir() / f).exists() for f in speech.OWW_SUPPORT)},
            "satellites": rt.sats.status(),
            "jobs": list(jobs.items.values()),
            "last": rt.agent.last,
        }

    @app.post("/api/config/{section}")
    async def save_section(section: str, req: Request):
        if section not in SECTIONS:
            raise HTTPException(404)
        new = config.unmask(await req.json(), rt.cfg.get(section))
        rt.cfg[section] = new
        config.save(rt.cfg)
        await rt.apply()
        return {"ok": True}

    @app.get("/api/jobs/{job_id}")
    async def job(job_id: str):
        j = jobs.get(job_id)
        if not j:
            raise HTTPException(404)
        return j

    # ------------------------------------------------------------ LLM

    @app.post("/api/test/llm")
    async def test_llm(req: Request):
        ep = await req.json()
        old = next((e for e in rt.cfg["llm"]["endpoints"] if e.get("name") == ep.get("name")), {})
        ep = config.unmask(ep, old)
        if not ep.get("url"):
            raise HTTPException(400, "Enter the endpoint URL first.")
        return await llm.test_endpoint(ep)

    @app.post("/api/builtin/install")
    async def builtin_install(req: Request):
        model = (await req.json()).get("model")
        if model not in BUILTIN_MODELS:
            raise HTTPException(400, "unknown model")
        return {"job": builtin.install(model)}

    @app.post("/api/test/builtin")
    async def test_builtin():
        b = rt.cfg["llm"]["builtin"]
        if not b.get("enabled"):
            raise HTTPException(400, "Switch the built-in model on and save first.")
        return await llm.test_endpoint({"url": f"http://127.0.0.1:{b['port']}/v1",
                                        "model": "openset-llm", "timeout": 300})

    # ------------------------------------------------------------ STT

    @app.post("/api/stt/download")
    async def stt_download(req: Request):
        name = (await req.json()).get("model")
        if name not in speech.WHISPER_MODELS:
            raise HTTPException(400, "unknown model")
        return {"job": jobs.run_func(f"Download speech model {name}", lambda: speech.stt.download(name))}

    @app.post("/api/test/stt")
    async def test_stt(audio: UploadFile = File(...)):
        data = await audio.read()
        t0 = time.monotonic()
        text = await asyncio.to_thread(speech.stt.transcribe, rt.cfg, speech.wav_to_mono16k(data))
        return {"text": text, "seconds": round(time.monotonic() - t0, 1)}

    # ------------------------------------------------------------ voices

    @app.get("/api/voices/catalog")
    async def voice_catalog():
        cache = config.path("cache") / "piper-voices.json"
        if not cache.exists() or time.time() - cache.stat().st_mtime > 7 * 86400:
            def fetch():
                import urllib.request
                with urllib.request.urlopen(speech.VOICE_CATALOG, timeout=30) as r:
                    cache.write_bytes(r.read())
            await asyncio.to_thread(fetch)
        data = json.loads(cache.read_text())
        out = []
        for key, v in data.items():
            size = sum(f["size_bytes"] for p, f in v["files"].items() if p.endswith(".onnx"))
            out.append({"key": key, "lang": v["language"]["code"], "lang_name": v["language"]["name_english"],
                        "country": v["language"].get("country_english", ""), "name": v["name"],
                        "quality": v["quality"], "speakers": v["num_speakers"], "mb": round(size / 1e6)})
        return sorted(out, key=lambda x: x["key"])

    @app.post("/api/voices/download")
    async def voice_download(req: Request):
        key = (await req.json()).get("key", "")
        cache = config.path("cache") / "piper-voices.json"
        data = json.loads(cache.read_text()) if cache.exists() else {}
        v = data.get(key)
        if not v or not _NAME.match(key):
            raise HTTPException(400, "Unknown voice; open the catalog first.")
        d = speech.tts.voice_dir()
        files = []
        for p in v["files"]:
            suffix = ".MODEL_CARD" if p.endswith("MODEL_CARD") else (".onnx.json" if p.endswith(".onnx.json") else ".onnx")
            files.append((speech.VOICE_BASE + p, d / f"{key}{suffix}"))
        files.sort(key=lambda f: f[1].name.endswith(".onnx"))  # small files first
        return {"job": jobs.download(f"Download voice {key}", files)}

    @app.post("/api/voices/upload")
    async def voice_upload(model: UploadFile = File(...), meta: UploadFile = File(...)):
        name = Path(model.filename or "").name
        if not name.endswith(".onnx"):
            raise HTTPException(400, "The voice file must end in .onnx.")
        name = name[:-5]
        if not _NAME.match(name):
            raise HTTPException(400, "Use a file name of letters, digits, dot, dash or underscore.")
        raw = await meta.read()
        try:
            m = json.loads(raw)
            rate = m["audio"]["sample_rate"]
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, "The .onnx.json file is not a Piper voice config (no audio.sample_rate).")
        d = speech.tts.voice_dir()
        part = d / f"{name}.onnx.part"
        with open(part, "wb") as f:
            shutil.copyfileobj(model.file, f, 1 << 20)
        if part.stat().st_size < 1_000_000:
            part.unlink()
            raise HTTPException(400, "That .onnx file is too small to be a voice.")
        (d / f"{name}.onnx.json").write_bytes(raw)
        part.replace(d / f"{name}.onnx")
        return {"ok": True, "name": name, "rate": rate}

    @app.delete("/api/voices/{name}")
    async def voice_delete(name: str):
        if not _NAME.match(name):
            raise HTTPException(400)
        speech.tts.remove(name)
        if rt.cfg["tts"]["voice"] == name:
            rt.cfg["tts"]["voice"] = ""
            config.save(rt.cfg)
        return {"ok": True}

    @app.post("/api/test/tts")
    async def test_tts(req: Request):
        body = await req.json()
        voice = body.get("voice") or rt.cfg["tts"]["voice"]
        if not voice:
            raise HTTPException(400, "Pick a voice first.")
        text = str(body.get("text") or f"Hello, I'm {rt.cfg['assistant']['name']}.")[:500]
        wav = await asyncio.to_thread(speech.tts.synth_wav, rt.cfg, text, voice)
        return Response(wav, media_type="audio/wav")

    # ------------------------------------------------------------ wake word

    @app.post("/api/wake/download")
    async def wake_download(req: Request):
        name = (await req.json()).get("name")
        files = [(speech.OWW_RELEASE + f, speech.wake_dir() / f) for f in speech.OWW_SUPPORT
                 if not (speech.wake_dir() / f).exists()]
        if name:
            if name not in speech.OWW_PRETRAINED:
                raise HTTPException(400, "unknown model")
            files.append((speech.OWW_RELEASE + speech.OWW_PRETRAINED[name], speech.wake_dir() / f"{name}.onnx"))
        return {"job": jobs.download(f"Download wake word {name or 'support files'}", files)}

    @app.post("/api/wake/upload")
    async def wake_upload(model: UploadFile = File(...)):
        name = Path(model.filename or "").name
        if not name.endswith(".onnx") or not _NAME.match(name[:-5]) or name in speech.OWW_SUPPORT:
            raise HTTPException(400, "Upload an openWakeWord .onnx model with a plain file name.")
        with open(speech.wake_dir() / name, "wb") as f:
            shutil.copyfileobj(model.file, f, 1 << 20)
        return {"ok": True, "name": name[:-5]}

    # ------------------------------------------------------------ satellites / integrations

    @app.post("/api/test/satellite")
    async def test_sat(req: Request):
        b = await req.json()
        try:
            return await satellites.describe(b["host"], int(b["port"]))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e) or type(e).__name__}

    @app.post("/api/test/homeassistant")
    async def test_ha(req: Request):
        conf = config.unmask(await req.json(), rt.cfg["integrations"]["homeassistant"])
        conf["enabled"] = True
        try:
            return await HomeAssistant(conf).test()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e) or type(e).__name__}

    @app.post("/api/test/mcp")
    async def test_mcp(req: Request):
        conf = await req.json()
        old = next((s for s in rt.cfg["integrations"]["mcp"] if s.get("name") == conf.get("name")), {})
        conf = config.unmask(conf, old)
        try:
            return await MCPServer(conf).test()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e) or type(e).__name__}

    # ------------------------------------------------------------ talk

    @app.post("/api/chat")
    async def chat(req: Request):
        body = await req.json()
        text = str(body.get("text", "")).strip()
        if not text:
            raise HTTPException(400, "Say something.")
        res = await rt.agent.ask(text, conversation_id=str(body.get("conversation_id") or "web"))
        return await _with_audio(res, body.get("speak", True))

    @app.post("/api/talk")
    async def talk(audio: UploadFile = File(...), conversation_id: str = "web"):
        data = await audio.read()
        t0 = time.monotonic()
        text = await asyncio.to_thread(speech.stt.transcribe, rt.cfg, speech.wav_to_mono16k(data))
        stt_s = round(time.monotonic() - t0, 1)
        if not text:
            return {"text": "", "reply": "", "stt_seconds": stt_s}
        res = await rt.agent.ask(text, conversation_id=conversation_id)
        return await _with_audio(dict(res, stt_seconds=stt_s), True)

    async def _with_audio(res: dict[str, Any], speak: bool) -> dict[str, Any]:
        res = dict(res)
        if speak and rt.cfg["tts"]["voice"] and res.get("reply"):
            try:
                wav = await asyncio.to_thread(speech.tts.synth_wav, rt.cfg, res["reply"])
                res["audio"] = base64.b64encode(wav).decode()
            except Exception as e:  # noqa: BLE001
                res["tts_error"] = str(e)
        return res

    @app.get("/api/export")
    async def export():
        data = config.masked(rt.cfg)
        return Response(json.dumps(data, indent=2), media_type="application/json",
                        headers={"Content-Disposition": "attachment; filename=mavis-config.json"})

    return app
