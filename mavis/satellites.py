"""Wyoming satellites: Mavis connects to each one as its controller.

A Wyoming satellite (wyoming-satellite on a Pi, an ESP32 or Echo firmware in
Wyoming mode) is a server; the controller connects and sends ``run-satellite``.
When the satellite hears its wake word it sends ``run-pipeline`` and streams
microphone audio. Mavis decides when the speaker stopped, transcribes, asks
the assistant, and streams the spoken answer back.

If the satellite asks for ``start_stage: wake`` (wake word on the server),
Mavis runs openWakeWord on the stream, when a wake model is set up.

Only one controller can own a satellite: remove it from Home Assistant (or
anything else) before adding it here.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from wyoming.asr import Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.error import Error
from wyoming.info import Describe, Info
from wyoming.ping import Ping, Pong
from wyoming.pipeline import RunPipeline
from wyoming.satellite import RunSatellite
from wyoming.tts import Synthesize
from wyoming.vad import VoiceStarted, VoiceStopped
from wyoming.wake import Detection

from . import speech

log = logging.getLogger(__name__)


async def describe(host: str, port: int) -> dict[str, Any]:
    """Ask a satellite what it is (setup test)."""
    async with AsyncTcpClient(host, port) as c:
        await c.write_event(Describe().event())
        while True:
            ev = await asyncio.wait_for(c.read_event(), timeout=5)
            if ev is None:
                raise ConnectionError("satellite closed the connection")
            if Info.is_type(ev.type):
                info = Info.from_event(ev)
                sat = info.satellite
                return {"ok": True, "name": sat.name if sat else None,
                        "satellite": bool(sat), "description": sat.description if sat else None,
                        "area": getattr(sat, "area", None) if sat else None}


class Satellite:
    def __init__(self, conf: dict[str, Any], app) -> None:
        self.conf = conf
        self.app = app  # the Mavis runtime: .cfg, .agent
        self.state = "disconnected"
        self.last_text = ""
        self.last_reply = ""
        self.error = ""
        self._task: asyncio.Task | None = None
        self._client: AsyncTcpClient | None = None
        self._wlock = asyncio.Lock()

    @property
    def name(self) -> str:
        return self.conf.get("name") or f"{self.conf['host']}:{self.conf['port']}"

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def status(self) -> dict[str, Any]:
        return {"name": self.name, "state": self.state, "error": self.error,
                "heard": self.last_text, "said": self.last_reply}

    async def _send(self, ev) -> None:
        async with self._wlock:
            if self._client:
                await self._client.write_event(ev.event())

    async def _run(self) -> None:
        backoff = 2
        while True:
            try:
                self.state = "connecting"
                async with AsyncTcpClient(self.conf["host"], int(self.conf["port"])) as c:
                    self._client = c
                    await self._send(RunSatellite())
                    self.state, self.error, backoff = "idle", "", 2
                    await self._session(c)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.error = str(e) or type(e).__name__
                log.info("satellite %s: %s", self.name, self.error)
            self._client = None
            self.state = "disconnected"
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _session(self, c: AsyncTcpClient) -> None:
        cfg = self.app.cfg
        mode = "idle"
        audio: list = []
        endpointer = None
        wake = None
        while True:
            ev = await c.read_event()
            if ev is None:
                raise ConnectionError("satellite disconnected")
            if Ping.is_type(ev.type):
                await self._send(Pong(text=Ping.from_event(ev).text))
            elif RunPipeline.is_type(ev.type):
                rp = RunPipeline.from_event(ev)
                cfg = self.app.cfg
                audio, endpointer = [], speech.Endpointer(cfg)
                if rp.start_stage.value == "wake":
                    if cfg["wake"]["model"]:
                        wake, mode = speech.WakeDetector(cfg), "wake"
                    else:
                        await self._send(Error(text="no wake word model set up in Mavis",
                                               code="wake-word-not-configured"))
                        mode = "idle"
                else:
                    mode = "listen"
                self.state = mode
            elif AudioChunk.is_type(ev.type) and mode in ("wake", "listen"):
                ch = AudioChunk.from_event(ev)
                a = speech.to_mono16k(ch.audio, ch.rate, ch.width, ch.channels)
                if mode == "wake":
                    if await asyncio.to_thread(wake.feed, a):
                        await self._send(Detection(name=wake.name, timestamp=ch.timestamp))
                        mode = self.state = "listen"
                        endpointer = speech.Endpointer(cfg)
                    continue
                audio.append(a)
                was = endpointer.started
                result = endpointer.feed(a)
                if endpointer.started and not was:
                    await self._send(VoiceStarted())
                if result:
                    await self._send(VoiceStopped())
                    mode = "idle"
                    if result == "timeout":
                        await self._send(Error(text="no speech heard", code="stt-no-text-recognized"))
                        self.state = "idle"
                    else:
                        asyncio.create_task(self._answer(cfg, audio))
                        audio = []

    async def _answer(self, cfg: dict[str, Any], chunks: list) -> None:
        import numpy as np
        self.state = "thinking"
        try:
            text = await asyncio.to_thread(speech.stt.transcribe, cfg, np.concatenate(chunks))
            self.last_text = text
            if not text:
                await self._send(Error(text="no speech recognized", code="stt-no-text-recognized"))
                return
            await self._send(Transcript(text=text))
            res = await self.app.agent.ask(text, conversation_id=f"sat:{self.name}")
            reply = res["reply"]
            self.last_reply = reply
            await self._send(Synthesize(text=reply))
            self.state = "speaking"
            pcm, rate = await asyncio.to_thread(speech.tts.synth, cfg, reply)
            ts = 0
            await self._send(AudioStart(rate=rate, width=2, channels=1, timestamp=0))
            step = 2048
            for i in range(0, len(pcm), step):
                await self._send(AudioChunk(rate=rate, width=2, channels=1, audio=pcm[i:i + step], timestamp=ts))
                ts += int(step / 2 / rate * 1000)
            await self._send(AudioStop(timestamp=ts))
        except Exception as e:  # noqa: BLE001
            log.exception("satellite %s turn failed", self.name)
            self.error = str(e)
            try:
                await self._send(Error(text=str(e)[:200], code="mavis-error"))
            except Exception:  # noqa: BLE001
                pass
        finally:
            self.state = "idle"


class Satellites:
    def __init__(self, app) -> None:
        self.app = app
        self.items: list[Satellite] = []

    async def reload(self) -> None:
        for s in self.items:
            await s.stop()
        self.items = [Satellite(c, self.app) for c in self.app.cfg["satellites"]
                      if c.get("enabled", True) and c.get("host")]
        for s in self.items:
            s.start()

    def status(self) -> list[dict[str, Any]]:
        return [s.status() for s in self.items]
