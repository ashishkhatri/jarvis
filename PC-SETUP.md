# Running Jarvis on your PC (development)

Your PC runs LM Studio and Jarvis side by side, and its microphone and speakers act as the
first "room". Once everything works, the same code moves to Proxmox (see README.md) and the
Wi-Fi mic boards replace the PC mic.

## 1. One-time setup (Windows, PowerShell)

```powershell
# Install uv (Python manager)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
# Close and reopen PowerShell, then:
cd C:\Users\<you>\jarvis
copy .env.example .env
notepad .env
```

In `.env`, set `LLM_BASE_URL=http://localhost:1234/v1` and `LLM_MODEL` to the exact model id
LM Studio shows (or that `http://localhost:1234/v1/models` lists).

```powershell
uv sync --extra dev --extra voice
uv run pytest -q            # 17 tests, no model or mic needed
uv run jarvis check         # model link + tool calling
uv run jarvis chat          # type to Jarvis
```

## 2. Voice on the PC

Test each piece on its own first, then together:

```powershell
uv run jarvis voice --list-devices      # find your mic and speakers
uv run jarvis say "Good evening, sir. All systems are operational."
uv run jarvis hear --seconds 5          # speak; prints your level and what Whisper heard
uv run jarvis voice                     # the real thing: say "Hey Jarvis"
```

The first run downloads the British voice (~60 MB), the wake word model and Whisper
`small.en` (~500 MB).

How a conversation goes:

1. Say **"Hey Jarvis"** (or "Hey Jarvis, what time is it?" in one breath). You hear a chime.
2. Speak. A short pause ends your turn.
3. Jarvis replies out loud.
4. For about 8 seconds you can carry on **without** the wake word. Say "never mind" or just
   stay quiet to end.

**Use headphones or keep the speakers quiet at first.** A normal PC mic hears the speakers,
so Jarvis ignores the mic while it's talking and you can't interrupt it. The XVF3800 boards
cancel their own speaker, so interrupting will work with them.

If a different mic or speaker is the default, set `AUDIO_INPUT` / `AUDIO_OUTPUT` in `.env`
to the number or name from `--list-devices`.

## 3. Tuning

| Problem | Setting |
| --- | --- |
| Wakes up by itself | Raise `WAKE_THRESHOLD` (0.6–0.7) |
| Doesn't hear "Hey Jarvis" | Lower `WAKE_THRESHOLD` (0.35–0.45); check `jarvis hear` level |
| Cuts you off mid-sentence | Tell me; the pause length is 0.8 s and can be raised |
| Slow to transcribe | `STT_MODEL=base.en`, or use the GPU (below) |
| Mishears words | `STT_MODEL=medium.en` |
| Long silence before replies | Turn "Enable Thinking" off for the model in LM Studio |

**Speech-to-text on the 5090:** set `STT_DEVICE=cuda`, `STT_COMPUTE=float16`,
`STT_MODEL=large-v3-turbo`. On Windows this needs NVIDIA's cuBLAS and cuDNN libraries;
if it errors on start, tell me the message and we'll add them.

## How the voice code is laid out

```
jarvis/voice/endpoint.py    AudioEndpoint: the interface every room implements
jarvis/voice/local.py       LocalEndpoint: PC mic + speakers
jarvis/voice/session.py     RoomSession: wake -> listen -> transcribe -> think -> speak -> follow-up
jarvis/voice/endpointer.py  when you start/stop talking
jarvis/voice/engines.py     wake word (openWakeWord), Whisper, Piper voice
```

The Wi-Fi boards will be one more file, a network AudioEndpoint, and use the same session.
