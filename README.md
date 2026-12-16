# Mavis

A self-hosted voice assistant server in one container. Point it at a language model, pick a speech
recognizer and a voice, connect microphones, and talk to it. A guided setup in the browser walks you
through each step and tests it before you move on.

- **Any OpenAI-compatible model**: Ollama, llama.cpp, vLLM, LM Studio or a hosted API. List several and
  Mavis falls back down the list when one is busy or offline.
- **Optional built-in model**: no model server? Mavis can download a small ternary model that runs on the
  CPU ([openset-llm](https://github.com/opensetlabs/openset-llm)).
- **Speech recognition**: [faster-whisper](https://github.com/SYSTRAN/faster-whisper), on the CPU.
- **Voices**: [Piper](https://github.com/OHF-Voice/piper1-gpl). Pick one from the catalog or upload your own `.onnx` voice.
- **Satellites**: any [Wyoming](https://github.com/OHF-Voice/wyoming) satellite (`wyoming-satellite` on
  a Raspberry Pi, ESP32 and other firmware in Wyoming mode), plus push-to-talk in the browser.
- **Tools**: the time and date out of the box. Optionally Home Assistant (reading states always; controlling
  devices only once you allow it) and any MCP server (read-only tools by default).
- **No Home Assistant needed.**

Mavis ships **no model weights and no voices**. Everything is downloaded into `/data` only when you
choose it in the setup, and the license of each voice is shown next to it.

## Quick start

```sh
git clone <this repo> mavis && cd mavis
docker compose up -d --build
```

Open `http://localhost:8700` and follow the setup:

| Step | What you do | What gets tested |
|---|---|---|
| 1 Welcome | Choose the admin password, read the hardware report | |
| 2 Language model | Add endpoints in fallback order, or download the built-in model | It answers and makes a tool call |
| 3 Speech recognition | Pick a Whisper size and download it | Hold the button, see your words |
| 4 Voice | Download from the Piper catalog or upload `.onnx` + `.onnx.json` | Play a sample |
| 5 Wake word (optional) | Only for satellites that stream audio all the time | |
| 6 Satellites | Add Wyoming devices by address | Mavis asks each device what it is |
| 7 Tools (optional) | Home Assistant, MCP servers | Shows exactly which tools the model gets |
| 8 Personality | Name, timezone, instructions | A test conversation |

Everything can be changed later under **Settings**. **Status** shows the satellites, the model chain
and the last conversation turn.

### The microphone in the browser

Browsers only allow the microphone on `https://` or on `http://localhost`. To use push-to-talk from
another machine, put Mavis behind a reverse proxy with TLS (Caddy, Traefik, nginx). Typing works over
plain http.

## Satellites

Mavis connects to each satellite as its controller, the same way Home Assistant does. **A satellite
serves one controller at a time**, so remove it from Home Assistant before adding it to Mavis.

A Raspberry Pi with a microphone and speaker:

```sh
# on the Pi, with https://github.com/OHF-Voice/wyoming-satellite installed
script/run --name kitchen --uri tcp://0.0.0.0:10700 \
  --mic-command 'arecord -r 16000 -c 1 -f S16_LE -t raw' \
  --snd-command 'aplay -r 22050 -c 1 -f S16_LE -t raw' \
  --wake-uri tcp://127.0.0.1:10400 --wake-word-name hey_mycroft   # local openWakeWord
```

Then add `kitchen` at the Pi's address, port 10700, in the setup. When the satellite hears its wake
word, Mavis listens until you stop speaking, transcribes, answers and streams the reply back.

If a satellite has no wake word of its own and streams audio all the time, set one up in step 5 and
Mavis listens for it.

## Models

Any server with `POST /v1/chat/completions` works. Voice control needs **tool calling**, which the
setup test checks. Endpoints are tried top to bottom. A connection error, timeout or 5xx passes the
turn to the next one; once a tool has run, the turn is not repeated elsewhere.

Per endpoint you can set:
- **Small model**: offered only the built-in and Home Assistant tools, which keeps prompts short on CPUs.
- **Cut tool results at**: trims long tool output so a slow model doesn't spend a minute reading it.

### Built-in model

[openset-llm](https://github.com/opensetlabs/openset-llm) (MIT) serves ternary Bonsai models on the
CPU, and the engine is part of the image. Download a model in step 2:

| Model | Memory | Notes |
|---|---|---|
| 2B | ~2 GB | chat and simple tool calls |
| 4B | ~4 GB | good small default |
| 9B | ~4 GB | best tool use on a CPU; slower to read long prompts |

It is always last in the fallback chain. To leave the CPU to other work, cap the container with
`cpus:` in `docker-compose.yml`.

## Voices and licenses

The Piper catalog lists ~190 voices in over 50 languages. **Each has its own license**. Read the model
card shown next to a voice, especially before any commercial use. Only upload voices you have the
right to use: voices trained to imitate a real person or a film character usually come without one.

The ready-made openWakeWord models are CC BY-NC-SA 4.0 (non-commercial). Train your own wake word
(for example "hey Mavis") with openWakeWord's training notebook and upload the `.onnx`.

## Security

- Settings and secrets (API keys, the Home Assistant token) live in `/data/config.json` (mode 600) and
  are never sent back to the browser.
- Controlling Home Assistant devices is **off** until you tick it, and limited to the domains you list.
- MCP servers start in **read-only** mode: only tools the server marks `readOnlyHint` are offered.
- Don't publish port 8700 to the internet. Anyone with the admin password can change what the
  assistant may do.

## Running without Docker

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt && pip install --no-deps openwakeword==0.6.0
MAVIS_DATA=./data MAVIS_PORT=8700 python -m mavis
```

The built-in model is only available in the container (or set `OPENSET_LLM_HOME` to an openset-llm install).

| Variable | Default | |
|---|---|---|
| `MAVIS_DATA` | `/data` | settings, downloaded models and voices |
| `MAVIS_PORT` | `8700` | web UI and API |
| `MAVIS_HOST` | `0.0.0.0` | listen address |
| `TZ` | | fallback timezone if none is set in the setup |
| `MAVIS_LOG` | `INFO` | log level |

## Layout

```
mavis/
  agent.py         conversation loop: persona, history, tool rounds, fallback chain
  llm.py           OpenAI-compatible endpoints and the setup test
  speech.py        faster-whisper, Piper, openWakeWord, end-of-speech detection
  satellites.py    Wyoming controller for satellites
  builtin_llm.py   the optional built-in CPU model
  tools/           built-ins, Home Assistant, MCP client
  web.py, web/     API, setup wizard, settings, talk page
```

## License

MIT for Mavis itself. Third-party parts keep their own licenses: Piper (`piper-tts`) is GPL-3.0, so an
image you build and *distribute* is covered by the GPL. faster-whisper is MIT, openWakeWord's code is
Apache-2.0, openset-llm is MIT, and Wyoming is MIT. Models and voices are not part of this repository.
