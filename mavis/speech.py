"""Speech to text (faster-whisper), text to speech (Piper), wake word
(openWakeWord, optional) and a simple energy VAD. Models live under /data and
are only fetched when the user asks for them in the setup."""

from __future__ import annotations

import io
import json
import logging
import threading
import wave
from pathlib import Path
from typing import Any

import numpy as np

from . import config

log = logging.getLogger(__name__)

RATE = 16000  # what STT and wake word want

WHISPER_MODELS = {
    "tiny.en": "~75 MB, fastest, rough",
    "base.en": "~145 MB, good default on CPU",
    "small.en": "~480 MB, better, ~3x slower",
    "medium.en": "~1.5 GB, best English, slow without a GPU",
    "base": "~145 MB, multilingual",
    "small": "~480 MB, multilingual",
}


def to_mono16k(pcm: bytes, rate: int, width: int = 2, channels: int = 1) -> np.ndarray:
    """int16 PCM bytes at any rate/channels -> float32 mono 16 kHz in [-1, 1]."""
    if width != 2:
        raise ValueError("only 16-bit audio is supported")
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        a = a.reshape(-1, channels).mean(axis=1)
    if rate != RATE and len(a):
        n = int(len(a) * RATE / rate)
        a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)
    return a


def wav_to_mono16k(data: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(data)) as w:
        return to_mono16k(w.readframes(w.getnframes()), w.getframerate(), w.getsampwidth(), w.getnchannels())


# ---------------------------------------------------------------- STT

class STT:
    def __init__(self) -> None:
        self._model = None
        self._name = ""
        self._lock = threading.Lock()

    def model_dir(self) -> Path:
        return config.path("models", "whisper")

    def installed(self) -> list[str]:
        d = self.model_dir()
        out = []
        for name in WHISPER_MODELS:
            repo = d / f"models--Systran--faster-whisper-{name}"
            if repo.exists() and any(repo.glob("snapshots/*/model.bin")):
                out.append(name)
        return out

    def download(self, name: str) -> None:
        from faster_whisper.utils import download_model
        download_model(name, cache_dir=str(self.model_dir()))

    def load(self, cfg: dict[str, Any]):
        name = cfg["stt"]["model"]
        with self._lock:
            if self._model is None or self._name != name:
                from faster_whisper import WhisperModel
                log.info("loading whisper %s", name)
                self._model = WhisperModel(name, device="cpu", compute_type=cfg["stt"]["compute_type"],
                                           download_root=str(self.model_dir()))
                self._name = name
            return self._model

    def transcribe(self, cfg: dict[str, Any], audio: np.ndarray) -> str:
        model = self.load(cfg)
        lang = cfg["stt"].get("language") or None
        if cfg["stt"]["model"].endswith(".en"):
            lang = "en"
        segs, _ = model.transcribe(audio, language=lang, beam_size=int(cfg["stt"]["beam_size"]),
                                   vad_filter=False)
        return " ".join(s.text.strip() for s in segs).strip()


# ---------------------------------------------------------------- TTS

VOICE_CATALOG = "https://huggingface.co/rhasspy/piper-voices/resolve/main/voices.json"
VOICE_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"


class TTS:
    def __init__(self) -> None:
        self._voice = None
        self._name = ""
        self._lock = threading.Lock()

    def voice_dir(self) -> Path:
        return config.path("voices")

    def voices(self) -> list[dict[str, Any]]:
        out = []
        for onnx in sorted(self.voice_dir().glob("*.onnx")):
            meta = onnx.with_suffix(".onnx.json")
            info: dict[str, Any] = {"name": onnx.stem, "ok": meta.exists(),
                                    "size_mb": round(onnx.stat().st_size / 1e6, 1)}
            if meta.exists():
                try:
                    m = json.loads(meta.read_text())
                    info["language"] = (m.get("language") or {}).get("code", "")
                    info["speakers"] = m.get("num_speakers", 1)
                    info["rate"] = (m.get("audio") or {}).get("sample_rate")
                except json.JSONDecodeError:
                    info["ok"] = False
            card = onnx.with_name(onnx.stem + ".MODEL_CARD")
            if card.exists():
                info["card"] = card.read_text()[:2000]
            out.append(info)
        return out

    def load(self, name: str):
        with self._lock:
            if self._voice is None or self._name != name:
                from piper import PiperVoice
                path = self.voice_dir() / f"{name}.onnx"
                if not path.exists():
                    raise FileNotFoundError(f"voice {name} is not installed")
                self._voice = PiperVoice.load(str(path))
                self._name = name
            return self._voice

    def synth(self, cfg: dict[str, Any], text: str, voice_name: str | None = None) -> tuple[bytes, int]:
        """Return (int16 mono PCM, sample rate)."""
        from piper import SynthesisConfig
        voice = self.load(voice_name or cfg["tts"]["voice"])
        sc = SynthesisConfig(length_scale=float(cfg["tts"].get("length_scale") or 1.0))
        if voice.config.num_speakers > 1:
            sc.speaker_id = int(cfg["tts"].get("speaker") or 0)
        pcm = bytearray()
        rate = voice.config.sample_rate
        for chunk in voice.synthesize(text, syn_config=sc):
            pcm += chunk.audio_int16_bytes
            rate = chunk.sample_rate
        return bytes(pcm), rate

    def synth_wav(self, cfg: dict[str, Any], text: str, voice_name: str | None = None) -> bytes:
        pcm, rate = self.synth(cfg, text, voice_name)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        return buf.getvalue()

    def remove(self, name: str) -> None:
        for p in self.voice_dir().glob(f"{name}.*"):
            if p.name in (f"{name}.onnx", f"{name}.onnx.json", f"{name}.MODEL_CARD"):
                p.unlink()
        if self._name == name:
            self._voice, self._name = None, ""


# ---------------------------------------------------------------- wake word

OWW_RELEASE = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
OWW_SUPPORT = ["melspectrogram.onnx", "embedding_model.onnx"]
OWW_PRETRAINED = {
    "hey_jarvis": "hey_jarvis_v0.1.onnx",
    "hey_mycroft": "hey_mycroft_v0.1.onnx",
    "hey_rhasspy": "hey_rhasspy_v0.1.onnx",
    "alexa": "alexa_v0.1.onnx",
}


def wake_dir() -> Path:
    return config.path("wake")


def wake_models() -> list[str]:
    return sorted(p.stem for p in wake_dir().glob("*.onnx") if p.name not in OWW_SUPPORT)


class WakeDetector:
    """One per audio stream (openWakeWord keeps state)."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        from openwakeword.model import Model
        d = wake_dir()
        name = cfg["wake"]["model"]
        self.name = name
        self.threshold = float(cfg["wake"]["threshold"])
        self.model = Model(wakeword_models=[str(d / f"{name}.onnx")], inference_framework="onnx",
                           melspec_model_path=str(d / "melspectrogram.onnx"),
                           embedding_model_path=str(d / "embedding_model.onnx"))
        self.buf = np.zeros(0, dtype=np.int16)

    def feed(self, audio: np.ndarray) -> bool:
        """Feed float32 16 kHz audio; True when the wake word was heard."""
        self.buf = np.concatenate([self.buf, (audio * 32767).astype(np.int16)])
        hit = False
        while len(self.buf) >= 1280:
            frame, self.buf = self.buf[:1280], self.buf[1280:]
            scores = self.model.predict(frame)
            if max(scores.values(), default=0) >= self.threshold:
                hit = True
        if hit:
            self.model.reset()
        return hit


# ---------------------------------------------------------------- VAD

class Endpointer:
    """Energy VAD with an adaptive noise floor. Decides when the speaker stopped."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        v = cfg["vad"]
        self.ratio = 1.0 + 4.0 * float(v["threshold"])  # how far above the floor counts as speech
        self.silence = float(v["silence_ms"]) / 1000
        self.max = float(v["max_seconds"])
        self.no_speech = float(v["no_speech_seconds"])
        self.floor = None
        self.t = 0.0
        self.speech_t = 0.0
        self.last_voice = 0.0
        self.started = False

    def feed(self, audio: np.ndarray) -> str | None:
        """Returns None (keep listening), 'end' (speech finished) or 'timeout'."""
        frame = 0.03
        for i in range(0, len(audio), int(RATE * frame)):
            chunk = audio[i:i + int(RATE * frame)]
            if not len(chunk):
                break
            rms = float(np.sqrt(np.mean(chunk ** 2))) + 1e-6
            self.t += len(chunk) / RATE
            if self.floor is None:
                self.floor = rms
            voiced = rms > max(self.floor * self.ratio, 0.006)
            if voiced:
                self.speech_t += len(chunk) / RATE
                self.last_voice = self.t
                if self.speech_t > 0.25:
                    self.started = True
            else:
                self.floor = 0.95 * self.floor + 0.05 * rms
            if self.started and self.t - self.last_voice > self.silence:
                return "end"
            if not self.started and self.t > self.no_speech:
                return "timeout"
            if self.t > self.max:
                return "end" if self.started else "timeout"
        return None


stt = STT()
tts = TTS()
