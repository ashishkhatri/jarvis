"""Room units: ESPHome voice satellites (e.g. a reSpeaker XVF3800 with a XIAO ESP32S3).

The board listens for its wake word itself and streams what you say after it. Jarvis connects to
it directly over ESPHome's native API (the job Home Assistant normally does; HA isn't involved),
finds where you stopped talking, transcribes it, asks the brain, and streams his answer back as
one WAV the board plays while the rest is still being spoken, sentence by sentence.

Set in .env:  SATELLITES=office@192.168.1.50   (more: comma-separated)
              SATELLITE_KEY=<the api_key from the board's ESPHome secrets>
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import secrets
import socket
import struct
import time
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
FRAME = 1280                      # 80 ms, what the endpointer works in
STREAM_TTL = 600                  # seconds a finished stream can still be fetched


def _fire(result) -> None:
    """aioesphomeapi's commands are plain calls in some versions and coroutines in others."""
    if inspect.isawaitable(result):
        asyncio.ensure_future(result)


def decode_audio(path, rate: int) -> np.ndarray:
    """A sound file as 16-bit mono at `rate`, with PyAV."""
    import av

    out = []
    with av.open(str(path)) as f:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in f.decode(audio=0):
            for piece in resampler.resample(frame):
                out.append(piece.to_ndarray().reshape(-1))
        for piece in resampler.resample(None):
            out.append(piece.to_ndarray().reshape(-1))
    if not out:
        raise ValueError("no audio in it")
    return np.concatenate(out).astype(np.int16)


def last_note(pcm: np.ndarray, rate: int) -> np.ndarray:
    """The last note of a sound, from where it starts to the end: the one that rings out fully."""
    x = np.asarray(pcm, dtype=np.float32)
    win = max(1, int(rate * 0.01))
    rms = np.sqrt(np.convolve(x * x, np.ones(win) / win, mode="same"))[::win]
    loud = np.nonzero(rms > rms.max() * 0.1)[0]
    if not len(loud):
        raise ValueError("silent")
    start = loud[0]
    for i in range(loud[0] + 6, loud[-1] + 1):   # each later note: energy jumping up again
        if rms[i] > 1.6 * rms[i - 2] and rms[i] > rms.max() * 0.2:
            start = i
    end = loud[-1] + 1
    return x[start * win:end * win]


def pitch_of(note: np.ndarray, rate: int) -> float:
    """Its strongest frequency between 200 Hz and 4 kHz."""
    spectrum = np.abs(np.fft.rfft(note * np.hanning(len(note))))
    freqs = np.fft.rfftfreq(len(note), 1 / rate)
    band = (freqs > 200) & (freqs < 4000)
    return float(freqs[band][np.argmax(spectrum[band])])


def notes_on(instrument: np.ndarray, rate: int, notes=(1320.0, 880.0), gap: float = 0.09) -> np.ndarray:
    """The instrument's last note re-tuned to each of `notes`, one after another (each new note
    starting `gap` s after the last, ringing on under it), like a two-note chime."""
    note = last_note(instrument, rate)
    source = pitch_of(note, rate)
    hits = []
    for target in notes:
        ratio = target / source                       # play it faster to go up, slower to go down
        positions = np.arange(0, len(note) - 1, ratio)
        hits.append(np.interp(positions, np.arange(len(note)), note))
    step = int(rate * gap)
    out = np.zeros(step * (len(hits) - 1) + max(len(h) for h in hits), dtype=np.float32)
    for i, hit in enumerate(hits):
        out[i * step:i * step + len(hit)] += hit
    fade = min(len(out) // 4, int(rate * 0.03))
    if fade:
        out[-fade:] *= np.linspace(1.0, 0.0, fade)
    peak = np.max(np.abs(out)) or 1.0
    level = min(1.0, np.max(np.abs(instrument)) / peak)  # as loud as the wake sound, no louder
    return np.clip(out * level, -32768, 32767).astype(np.int16)


def reversed_sound(pcm: np.ndarray, rate: int) -> np.ndarray:
    """Played backwards, without the silence its end becomes, and with short fades so the
    reversed attack doesn't click."""
    pcm = np.asarray(pcm, dtype=np.int16)[::-1]
    loud = np.nonzero(np.abs(pcm.astype(np.int32)) > 300)[0]
    if len(loud):
        pcm = pcm[max(0, loud[0] - int(rate * 0.01)): loud[-1] + int(rate * 0.05)]
    n = min(len(pcm) // 4, int(rate * 0.01))
    if n:
        ramp = np.linspace(0.0, 1.0, n)
        pcm = pcm.astype(np.float32)
        pcm[:n] *= ramp
        pcm[-n:] *= ramp[::-1]
        pcm = pcm.astype(np.int16)
    return pcm


def parse_satellites(spec: str) -> list[tuple[str, str]]:
    """"office@192.168.1.50, bedroom@192.168.1.51" -> [("office", "192.168.1.50"), ...]."""
    out = []
    for part in (spec or "").split(","):
        part = part.strip()
        if "@" in part:
            name, host = part.split("@", 1)
            if name.strip() and host.strip():
                out.append((name.strip().lower(), host.strip()))
    return out


def _event(name: str):
    """aioesphomeapi's VoiceAssistantEventType.VOICE_ASSISTANT_<name> (the bare name in tests)."""
    try:
        from aioesphomeapi import VoiceAssistantEventType
    except ImportError:
        return name
    return VoiceAssistantEventType[f"VOICE_ASSISTANT_{name}"]


# --- his answer, streamed as one WAV the board plays while it's still being made ---------------
@dataclass
class AudioStream:
    """His answer as it's being made. Any number of readers (several rooms, a retried download)
    each get all of it, from the start."""
    rate: int = 0
    chunks: list = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    created: float = field(default_factory=time.monotonic)
    closed: bool = False

    def _wake(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()   # readers wait on the next one

    def put(self, pcm: np.ndarray, rate: int) -> None:
        if not self.rate:
            self.rate = rate
        if rate != self.rate:   # (one voice, one rate; anything else would play at the wrong speed)
            idx = np.round(np.arange(0, len(pcm), rate / self.rate)).astype(int)
            pcm = pcm[idx[idx < len(pcm)]]
        pcm = self._level(np.asarray(pcm))
        self.chunks.append(np.asarray(pcm, dtype=np.int16).tobytes())
        self._wake()

    gain: float = 0.0

    def _level(self, pcm: np.ndarray) -> np.ndarray:
        """The voice model leaves plenty of headroom, so a small speaker sounds quiet. Bring the
        answer up to near full scale: the gain is set by the first sentence (so every sentence keeps
        the same loudness), at most 4x, and lowered if a later one would clip."""
        peak = int(np.max(np.abs(pcm.astype(np.int32)))) if len(pcm) else 0
        if not peak:
            return pcm
        target = 0.89 * 32767
        if not self.gain:
            self.gain = min(4.0, target / peak)
        self.gain = min(self.gain, target / peak)
        if self.gain <= 1.0:
            return pcm
        return np.clip(pcm.astype(np.float32) * self.gain, -32768, 32767).astype(np.int16)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._wake()


def wav_header(rate: int) -> bytes:
    """A WAV header for audio of unknown length (a stream): sizes set to the maximum."""
    big = 0xFFFFFFFF
    return (b"RIFF" + struct.pack("<I", big) + b"WAVE" + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", big - 36))


class AudioStreams:
    """Streams by unguessable id, fetched without signing in (the board can't sign in)."""

    def __init__(self):
        self._streams: dict[str, AudioStream] = {}

    def open(self, rate: int = 0) -> tuple[str, AudioStream]:
        """A new answer to stream. Give the voice's sample rate if it's known: then the WAV header
        goes out the moment the unit connects. (The unit's decoder reads the first bytes to tell
        what kind of audio it is, and gave up within 25 ms while the header waited for the first
        sentence to be spoken.)"""
        now = time.monotonic()
        for sid in [k for k, s in self._streams.items() if s.closed and now - s.created > STREAM_TTL]:
            self._streams.pop(sid, None)
        sid = secrets.token_urlsafe(18)
        self._streams[sid] = stream = AudioStream(rate=int(rate or 0))
        return sid, stream

    def get(self, sid: str) -> AudioStream | None:
        return self._streams.get(sid)

    async def body(self, stream: AudioStream, fmt: str = "wav"):
        """His answer as it's made, as WAV or FLAC: the header once the voice's rate is known
        (straight away, when it was given to open()), then each sentence."""
        while not stream.rate and not stream.closed:
            await stream.changed.wait()
        rate = stream.rate or 24_000
        flac = None
        if fmt == "flac":
            from .flac import FlacStream

            flac = FlacStream(rate)
            yield flac.header()
        else:
            yield wav_header(rate)
        sent = 0
        while True:
            while sent < len(stream.chunks):
                chunk = stream.chunks[sent]
                sent += 1
                out = flac.add(np.frombuffer(chunk, dtype=np.int16)) if flac else chunk
                if out:
                    yield out
            if stream.closed:
                if flac:
                    tail = flac.finish()
                    if tail:
                        yield tail
                return
            await stream.changed.wait()


# --- one room unit ------------------------------------------------------------------------------

def _plain(name: str) -> str:
    """'Hey Jarvis', 'hey_jarvis' and 'HeyJarvis' all as 'heyjarvis', for matching wake word names."""
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())

class Satellite:
    def __init__(self, manager: "Satellites", name: str, host: str, key: str, port: int = 6053):
        self.m = manager
        self.name = name
        self.host = host
        self.key = key
        self.port = port
        self.audio_format = "flac"   # what its speaker takes; read from the unit when it connects
        self.player_key = None       # its media player (for sounds outside an answer)
        self.services: dict = {}     # the firmware's API actions (start_va, stop_va...)
        self.client = None
        self.connected = False
        self._run: asyncio.Task | None = None
        self._listeners: list = []
        self._audio: asyncio.Queue | None = None

    @property
    def session(self) -> str:
        return f"room:{self.name}"

    async def run_forever(self) -> None:
        """Connect, and reconnect whenever the board drops off (power, Wi-Fi, a reflash)."""
        backoff = 2
        while True:
            try:
                await self._connect_once()
                backoff = 2
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("[%s] room unit at %s: %s", self.name, self.host, exc)
            self.connected = False
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)

    async def _connect_once(self) -> None:
        from aioesphomeapi import APIClient

        gone = asyncio.Event()

        async def on_stop(*_args) -> None:
            gone.set()

        client = APIClient(self.host, self.port, None, noise_psk=self.key or None, client_info="Jarvis")
        await client.connect(on_stop=on_stop, login=True)
        self.client = client
        info = await client.device_info()
        log.info("[%s] room unit connected: %s (ESPHome %s) at %s", self.name, info.name,
                 getattr(info, "esphome_version", "?"), self.host)
        # Take over its voice first: the unit only tells the connection running its voice which
        # wake words it has (anyone else gets an empty list).
        unsubscribe = self.m.subscribe(client, self)
        await asyncio.sleep(0.5)
        await self._follow_unit_log(client)
        await self._prefer_hey_jarvis(client)
        self.connected = True
        try:
            await gone.wait()
        finally:
            self.connected = False
            try:
                unsubscribe()
            except Exception:
                pass
            log.warning("[%s] room unit disconnected", self.name)

    def _wanted_wake_word(self) -> str:
        """SATELLITE_WAKE_WORD: which of the unit's wake words to listen for (default Hey Jarvis)."""
        settings = getattr(getattr(self.m, "j", None), "settings", None)
        return _plain(getattr(settings, "satellite_wake_word", "") or "jarvis")

    async def _prefer_hey_jarvis(self, client) -> None:
        """If the firmware lets you choose its wake word, choose "Hey Jarvis". Also reads what
        its speaker takes and how loud it's set."""
        try:
            entities, services = await client.list_entities_services()
        except Exception as exc:
            log.info("[%s] couldn't list the unit's settings: %s", self.name, exc)
            entities, services = [], []
        self.services = {getattr(sv, "name", ""): sv for sv in services or []}
        self._watch_wake_events(client)
        self._read_audio_formats(entities)
        for e in entities:   # its lights and switches: what can be turned on (LED effects, sounds)
            effects = list(getattr(e, "effects", None) or [])
            kind = type(e).__name__.replace("Info", "")
            if effects or kind in ("Light", "Switch"):
                log.info("[%s] %s %r%s", self.name, kind.lower(), getattr(e, "name", ""),
                         f": effects {', '.join(effects)}" if effects else "")
        self._set_volume(client, entities)
        self._listeners = []
        self._watch_volume(client, entities)
        self._watch_settings(client, entities)
        self._glow_on_speech(client, entities)
        if self._listeners:
            def on_state(state) -> None:
                for listener in self._listeners:
                    try:
                        listener(state)
                    except Exception:
                        log.debug("state listener failed", exc_info=True)
            try:
                _fire(client.subscribe_states(on_state))
            except Exception as exc:
                log.info("[%s] couldn't watch the unit's states: %s", self.name, exc)
        if await self._wake_word_by_voice_settings(client):
            return
        for e in entities:
            options = list(getattr(e, "options", None) or [])
            name = (getattr(e, "name", "") or "").lower()
            if not options:
                continue
            log.info("[%s] setting %r: %s", self.name, getattr(e, "name", ""), ", ".join(options))
            if "wake" in name and "sensitiv" not in name:
                wanted = self._wanted_wake_word()
                choice = next((o for o in options if wanted in _plain(o)), None)
                if choice:
                    client.select_command(e.key, choice)
                    log.info("[%s] wake word set to %r", self.name, choice)
                else:
                    log.warning("[%s] this firmware has no %r wake word (only: %s)", self.name, wanted, ", ".join(options))

    def _set_volume(self, client, entities) -> None:
        """Firmware starts its speaker at 50%, quiet on a small speaker: set SATELLITE_VOLUME."""
        volume = getattr(getattr(self.m, "j", None), "settings", None)
        volume = getattr(volume, "satellite_volume", 90) if volume is not None else 90
        if volume is None or volume < 0:
            return
        for e in entities:
            if hasattr(e, "supported_formats"):
                try:
                    _fire(client.media_player_command(e.key, volume=max(0, min(100, volume)) / 100))
                    log.info("[%s] speaker volume set to %d%%", self.name, volume)
                except Exception as exc:
                    log.info("[%s] couldn't set the speaker's volume: %s", self.name, exc)

    def _watch_wake_events(self, client) -> None:
        """The firmware reports every wake word it detects as a Home Assistant event (and drops it
        when nobody listens). Logged, so a unit that seems deaf shows whether it still hears
        "Hey Jarvis" and ignores it, or doesn't hear it at all."""
        def on_call(call) -> None:
            service = getattr(call, "service", "")
            if service == "esphome.wake_word_detected":
                data = dict(getattr(call, "data", {}) or {})
                word = str(data.get("wake_word") or "")
                log.info("[%s] the unit detected its wake word%s", self.name, f" ({word})" if word else "")
                if word.strip().lower() == "stop":
                    self.m.j.memory.log_heard(self.session, "Stop.", "Stopped him mid-answer | The unit's own "
                                              "\"stop\" word cut his answer off (a throat-clear can set it off too).")
                    # "Stop" while he talks: the firmware stops him itself and doesn't tell Jarvis the
                    # conversation's over, so the end sound is played here.
                    # It also counts as the end of the answer, so the unit would go on to listen for a
                    # reply: that's closed too. "Stop" means the conversation's over.
                    self._stopped_at = time.monotonic()

                    async def ended() -> None:
                        await asyncio.sleep(0.4)        # let it stop playing first
                        await self.end_conversation("you said stop")
                        self.m._session_over_sound(self)
                    asyncio.ensure_future(ended())
        subscribe = getattr(client, "subscribe_service_calls", None) or getattr(client, "subscribe_home_assistant_actions", None)
        if subscribe is None:
            return
        try:
            _fire(subscribe(on_call))
        except Exception as exc:
            log.info("[%s] couldn't follow the unit's events: %s", self.name, exc)

    def _watch_volume(self, client, entities) -> None:
        """Log the unit's speaker volume and mute when they're first reported and when they change:
        an answer that streams fine but isn't heard is often just a quiet or muted speaker."""
        players = {e.key: getattr(e, "name", "") for e in entities if hasattr(e, "supported_formats")}
        if not players:
            return
        last: dict[int, tuple] = {}

        def on_state(state) -> None:
            key = getattr(state, "key", None)
            if key not in players:
                return
            now = (round(float(getattr(state, "volume", 0) or 0) * 100), bool(getattr(state, "muted", False)),
                   str(getattr(state, "state", "")))
            if last.get(key) != now:
                last[key] = now
                log.info("[%s] speaker %r: volume %d%%%s, %s", self.name, players[key], now[0],
                         ", MUTED" if now[1] else "", now[2])
        self._listeners.append(on_state)

    def _watch_settings(self, client, entities) -> None:
        """Log what the unit's settings are set to (wake word sensitivity, DSP route...) when it
        reports them and when they change, and set the wake word sensitivity (SATELLITE_WAKE_SENSITIVITY:
        "slightly", "moderately" or "very") and the DSP route (SATELLITE_DSP_ROUTE: how the choice starts,
        e.g. "asr to stt" or "comms") if .env says to. The unit spots the wake word itself, so a
        missed "Hey Jarvis" leaves no trace; these settings are what decide it."""
        selects = {e.key: (getattr(e, "name", ""), list(e.options)) for e in entities if getattr(e, "options", None)}
        if not selects:
            return
        settings = getattr(getattr(self.m, "j", None), "settings", None)
        # setting name contains -> the choice wanted (matched by how it starts), from .env
        wants = {"sensitiv": (getattr(settings, "satellite_wake_sensitivity", "") or "").strip().lower(),
                 "dsp route": (getattr(settings, "satellite_dsp_route", "") or "").strip().lower()}
        last: dict[int, str] = {}

        def on_state(state) -> None:
            key = getattr(state, "key", None)
            if key not in selects:
                return
            name, options = selects[key]
            value = str(getattr(state, "state", ""))
            if last.get(key) != value:
                last[key] = value
                log.info("[%s] %r is set to %r (choices: %s)", self.name, name, value, ", ".join(options))
            for part, want in wants.items():
                if want and part in name.lower():
                    choice = next((o for o in options if o.lower().startswith(want)), None)
                    if choice is None:
                        log.warning("[%s] %r has no choice starting %r", self.name, name, want)
                    elif choice != value:
                        _fire(client.select_command(key, choice))
                        log.info("[%s] %r changed to %r", self.name, name, choice)

        self._listeners.append(on_state)

    def _glow_on_speech(self, client, entities) -> None:
        """A dim blue breathe on the LED ring while the unit hears someone talking (when it isn't in a
        conversation, which has its own lights), so you can see it's listening. SATELLITE_GLOW=0: off."""
        settings = getattr(getattr(self.m, "j", None), "settings", None)
        if settings is not None and not getattr(settings, "satellite_glow", True):
            return
        kind = lambda e: type(e).__name__.replace("Info", "")   # noqa: E731
        speech = {e.key: e.name for e in entities if kind(e) == "BinarySensor"
                  and re.search(r"speech|voice|vad|talk", getattr(e, "name", ""), re.I)}
        rings = [e for e in entities if kind(e) == "Light"]
        if not speech or not rings:
            sensors = [f"{kind(e).lower()} {getattr(e, 'name', '')!r}" for e in entities
                       if kind(e) in ("BinarySensor", "Sensor", "TextSensor")]
            log.info("[%s] no speech signal to light the ring by (the unit has: %s)", self.name,
                     ", ".join(sensors) or "no sensors")
            return
        ring = next((e for e in rings if "ring" in e.name.lower()), rings[0])
        effect = "Breathe" if "Breathe" in (getattr(ring, "effects", None) or []) else None
        log.info("[%s] the LED ring glows while %s says someone's talking", self.name, ", ".join(speech.values()))
        state = {"lit": False, "off": None}

        def busy() -> bool:
            return bool(self._run and not self._run.done())

        def light(on: bool) -> None:
            try:
                if on:
                    _fire(client.light_command(ring.key, state=True, brightness=0.3, rgb=(0.0, 0.35, 1.0),
                                               effect=effect))
                else:
                    _fire(client.light_command(ring.key, state=False))
                state["lit"] = on
            except Exception as exc:
                log.info("[%s] couldn't set the LED ring: %s", self.name, exc)

        def off_later() -> None:
            state["off"] = None
            if state["lit"] and not busy():
                light(False)

        def on_state(st) -> None:
            if getattr(st, "key", None) not in speech:
                return
            talking = bool(getattr(st, "state", False))
            if state["off"] is not None:
                state["off"].cancel()
                state["off"] = None
            if busy():                 # a conversation: the firmware's own lights
                state["lit"] = False
                return
            if talking and not state["lit"]:
                light(True)
            elif not talking and state["lit"]:
                state["off"] = asyncio.get_running_loop().call_later(1.2, off_later)

        self._listeners.append(on_state)

    def _read_audio_formats(self, entities) -> None:
        """Firmware made for Home Assistant plays only the format its announcement pipeline is set
        to (anything else: "Could not determine audio file type"). Its media player lists it."""
        formats = []
        for e in entities:
            for f in getattr(e, "supported_formats", None) or []:
                formats.append((str(getattr(f, "format", "")).lower(), getattr(f, "sample_rate", 0),
                                getattr(f, "purpose", "")))
        if not formats:
            log.info("[%s] the unit doesn't list its audio formats; sending %s", self.name, self.audio_format)
            return
        names = {f for f, _, _ in formats}
        self.player_key = next((getattr(e, "key", None) for e in entities if getattr(e, "supported_formats", None)), None)
        self.audio_format = "flac" if "flac" in names or "wav" not in names else "wav"
        log.info("[%s] the unit's speaker takes: %s; sending %s", self.name,
                 ", ".join(f"{f} {r} Hz ({p})" for f, r, p in formats), self.audio_format)

    async def _wake_word_by_voice_settings(self, client) -> bool:
        """Newer firmware lists its wake words in its voice settings and is told which to listen
        for (how Home Assistant's "wake word" dropdown works). True if this firmware does that."""
        get = getattr(client, "get_voice_assistant_configuration", None)
        if get is None:
            try:
                from importlib.metadata import version
                lib = version("aioesphomeapi")
            except Exception:
                lib = "?"
            log.info("[%s] this ESPHome library (aioesphomeapi %s) can't read voice settings", self.name, lib)
            return False
        try:
            config = await get(5.0)
        except Exception as exc:
            log.info("[%s] couldn't read the unit's voice settings: %s", self.name, exc)
            return False
        words = list(getattr(config, "available_wake_words", None) or [])
        if not words:
            log.info("[%s] the unit's voice settings list no wake words (%r)", self.name, config)
            return False
        names = {w.id: w.wake_word for w in words}
        active = list(getattr(config, "active_wake_words", None) or [])
        log.info("[%s] wake words on the unit: %s; listening for: %s", self.name,
                 ", ".join(names.values()), ", ".join(names.get(a, a) for a in active) or "none")
        wanted = self._wanted_wake_word()
        jarvis = next((w.id for w in words if wanted in _plain(w.wake_word or w.id)), None)
        if jarvis is None:
            log.warning("[%s] this firmware has no %r wake word (only: %s)", self.name, wanted,
                        ", ".join(names.values()))
            return True
        if active != [jarvis]:
            done = client.set_voice_assistant_configuration([jarvis])
            if inspect.isawaitable(done):
                await done
            # Say it's set only if the unit says so.
            try:
                now = list(getattr(await get(5.0), "active_wake_words", None) or [])
            except Exception as exc:
                now = [f"(couldn't check: {exc})"]
            if now == [jarvis]:
                log.info("[%s] wake word set to %r", self.name, names[jarvis])
            else:
                log.warning("[%s] asked the unit to listen for %r, but it's listening for: %s", self.name,
                            names[jarvis], ", ".join(names.get(a, a) for a in now) or "none")
        return True

    async def _follow_unit_log(self, client) -> None:
        """The unit's own log lines, in Jarvis's log as "[office] unit: ...": what it heard, what it
        did. The only way to see why a wake word got no answer."""
        seen: dict[str, list] = {}   # line -> [times repeated since last shown, when last shown]

        def on_log(msg) -> None:
            text = getattr(msg, "message", b"")
            text = text.decode("utf-8", "replace") if isinstance(text, (bytes, bytearray)) else str(text)
            text = re.sub(r"\x1b\[[0-9;]*m", "", text).strip()
            if not text:
                return
            if "Wake word ignored" in text and "stopping" in text:
                # "Hey Jarvis" while he was answering: this firmware only stops him. Start listening
                # again with its own start_va action, so it's an interruption, not just a stop.
                if getattr(self.m.j.settings, "satellite_listen_after_interrupt", True):
                    asyncio.ensure_future(self.m.listen_again(self, interrupted=self._run))
                else:
                    log.info("[%s] interrupted: he stopped; say \"Hey Jarvis\" again to go on", self.name)
            # The same line over and over (a stuck speaker logs 15 a second) is shown once a minute.
            now = time.monotonic()
            entry = seen.get(text)
            if entry and now - entry[1] < 60:
                entry[0] += 1
                return
            more = f" (and {entry[0]} more times in the last minute)" if entry and entry[0] else ""
            seen[text] = [0, now]
            if len(seen) > 500:
                seen.clear()
            log.info("[%s] unit: %s%s", self.name, text[:300], more)
        try:
            from aioesphomeapi import LogLevel
            level = LogLevel.LOG_LEVEL_INFO
        except Exception:
            level = None
        try:
            # dump_config: the unit lists its parts and settings once (its audio chip's firmware too)
            try:
                done = client.subscribe_logs(on_log, log_level=level, dump_config=True)
            except TypeError:
                done = client.subscribe_logs(on_log, log_level=level)
            if inspect.isawaitable(done):
                await done
        except Exception as exc:
            log.info("[%s] couldn't follow the unit's log: %s", self.name, exc)

    # -- the board's voice pipeline ------------------------------------------------------------
    async def on_start(self, conversation_id: str = "", flags: int = 0, audio_settings=None,
                       wake_word_phrase: str | None = None, *_args) -> int:
        """The board heard its wake word: take its audio over the API (port 0)."""
        if not wake_word_phrase and time.monotonic() - getattr(self, "_stopped_at", -99.0) < 4.0:
            # the unit going on to listen for a reply, right after you said "stop": not wanted
            log.info("[%s] not listening for a reply: you said stop", self.name)
            self.send("RUN_END")
            return 0
        interrupted = bool(self._run and not self._run.done())
        if interrupted:
            self._run.cancel()
        self._audio = asyncio.Queue()
        self._heard_audio = False
        self._run = asyncio.create_task(self.m.converse(self, conversation_id or "", self._audio))
        log.info("[%s] wake word%s%s", self.name, f" ({wake_word_phrase})" if wake_word_phrase else "",
                 " (interrupting the conversation before)" if interrupted else "")
        return 0

    async def end_conversation(self, why: str) -> None:
        """End whatever the unit is doing now: Jarvis's side, and the unit's own (its stop_va action)."""
        if not (self._run and not self._run.done()):
            return                                    # nothing running: nothing to stop
        self._run.cancel()
        log.info("[%s] conversation ended: %s", self.name, why)
        self.send("RUN_END")
        stop = self.services.get("stop_va")
        if stop is not None and self.client is not None:
            try:
                done = self.client.execute_service(stop, {})
                if inspect.isawaitable(done):
                    await done
            except Exception as exc:
                log.info("[%s] couldn't stop the unit listening: %s", self.name, exc)

    async def on_audio(self, data: bytes, *_args) -> None:
        if self._audio is not None:
            self._heard_audio = True
            self._audio.put_nowait(data)

    async def on_stop(self, *_args) -> None:
        """The unit stopped sending audio. When "Hey Jarvis" interrupts him, the unit ends the old
        conversation and starts a new one; a stop arriving before the new one has had any audio
        belongs to the old one, and would otherwise end the new one at once (the unit just goes quiet)."""
        if self._audio is None:
            return
        if not getattr(self, "_heard_audio", False):
            log.info("[%s] the unit said stop before sending any audio: taken as the end of the last conversation",
                     self.name)
            return
        log.info("[%s] the unit stopped sending audio", self.name)
        self._audio.put_nowait(None)

    def send(self, name: str, data: dict | None = None) -> None:
        if self.client is not None:
            self.client.send_voice_assistant_event(_event(name), {k: str(v) for k, v in (data or {}).items()})


class Satellites:
    """All the room units in SATELLITES, kept connected; runs their conversations."""

    def __init__(self, jarvis, hub, streams: AudioStreams | None = None):
        from .voice.endpointer import Endpointer

        self.j = jarvis
        self.hub = hub
        self.streams = streams or AudioStreams()
        self._make_endpointer = Endpointer
        s = jarvis.settings
        self.units = [Satellite(self, name, host, s.satellite_key) for name, host in parse_satellites(s.satellites)]
        self._tasks: list[asyncio.Task] = []

    def start(self) -> None:
        if not self.units:
            return
        try:
            import aioesphomeapi  # noqa: F401
        except ImportError:
            log.error("SATELLITES is set, but aioesphomeapi isn't installed (run jarvis-update)")
            return
        for unit in self.units:
            self._tasks.append(asyncio.create_task(unit.run_forever()))
        log.info("Room units: %s", ", ".join(f"{u.name} at {u.host}" for u in self.units))

    @staticmethod
    def subscribe(client, unit: Satellite):
        return client.subscribe_voice_assistant(handle_start=unit.on_start, handle_stop=unit.on_stop,
                                                handle_audio=unit.on_audio)

    def audio_url(self, unit: Satellite, sid: str) -> str:
        """Where the board fetches his answer: this server's own address on the board's network."""
        base = self.j.settings.satellite_audio_base
        if not base:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.connect((unit.host, 6053))
                    ip = sock.getsockname()[0]
            except OSError:
                ip = "127.0.0.1"
            base = f"http://{ip}:{self.j.settings.port}"
        return f"{base.rstrip('/')}/satellite/audio/{sid}.{getattr(unit, 'audio_format', 'wav')}"

    # -- a conversation turn -------------------------------------------------------------------
    async def converse(self, unit: Satellite, conversation_id: str, audio: asyncio.Queue) -> None:
        from .voice.endpointer import Endpointer
        from .voice.session import strip_wake_phrase

        started = time.monotonic()
        try:
            unit.send("RUN_START", {"conversation_id": conversation_id})
            unit.send("STT_START")
            endpointer = self._endpointer(unit)
            pcm = await self._listen(unit, audio, endpointer)
            if pcm is None:   # nobody spoke: the conversation's over
                unit.send("ERROR", {"code": "stt-no-text-recognized", "message": "I didn't hear anything."})
                unit.send("RUN_END")
                self._session_over_sound(unit)
                return
            stt, tts = await self.hub.speech()

            async def transcribe(pcm: np.ndarray) -> str:
                return strip_wake_phrase(await asyncio.to_thread(stt.transcribe, pcm)).strip()

            stopped = time.monotonic()      # you stopped talking (+ the silence it waits for)
            heard = await transcribe(pcm)
            stt_secs = time.monotonic() - stopped
            # A blip that came out as nothing (the tail of his own voice, a click) isn't you
            # answering: keep listening for the rest of the 6 s, instead of ending the conversation.
            for _ in range(3):
                if heard:
                    break
                left = 6.0 - (time.monotonic() - started)
                if left <= 0.5:
                    break
                log.info("[%s] heard %r: still listening", unit.name, heard)
                more = await self._listen(unit, audio, self._endpointer(unit), no_speech=left)
                if more is None:
                    break
                pcm = np.concatenate([pcm, more])
                heard = await transcribe(pcm)
            log.info("[%s] heard %r (%.1f s of audio, ended by %s)", unit.name, heard,
                     len(pcm) / SAMPLE_RATE, endpointer.ended_by or "?")
            unit.send("STT_END", {"text": heard})
            if not heard:
                unit.send("RUN_END")
                self._session_over_sound(unit)
                return
            from .voice.session import is_dismissal

            if is_dismissal(heard):   # "never mind", "stop", "that's all": stop listening, no answer
                log.info("[%s] %r: done listening", unit.name, heard)
                self.j.memory.log_heard(unit.session, heard, "Ended the conversation")
                unit.send("RUN_END")
                self._session_over_sound(unit)
                return
            unit.send("INTENT_START")
            t = await self._answer(unit, conversation_id, heard, tts, pcm)
            if t.get("first_audio"):
                t["replied"] = min(t["replied"], t["first_audio"])   # (the briefing starts before it's all written)
                pause = getattr(self.j.settings, "speech_pause", 1.6)
                log.info("[%s] his voice started %.1f s after the %.1f s pause that ended your turn: "
                         "speech-to-text %.1f s, thinking %.1f s, first words of speech %.1f s",
                         unit.name, t["first_audio"] - stopped, pause, stt_secs,
                         t["replied"] - t["asked"], t["first_audio"] - t["replied"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("[%s] conversation failed", unit.name)
            unit.send("ERROR", {"code": "jarvis-error", "message": str(exc)[:100]})
            unit.send("RUN_END")

    def _endpointer(self, unit: Satellite | None = None):
        """Ends a turn when you stop talking (Silero VAD decides what's speech)."""
        from .voice.endpointer import Endpointer

        pause = getattr(self.j.settings, "speech_pause", 1.6)
        return Endpointer(silence_seconds=pause, long_silence_seconds=pause + 0.8)

    async def _listen(self, unit: Satellite, audio: asyncio.Queue, endpointer,
                      no_speech: float = 6.0) -> np.ndarray | None:
        """What you said after the wake word, up to where you stopped talking."""
        endpointer.reset(no_speech_timeout=no_speech)
        frames: list[np.ndarray] = []
        pending = np.zeros(0, dtype=np.int16)
        while True:
            try:
                data = await asyncio.wait_for(audio.get(), timeout=10)
            except asyncio.TimeoutError:
                data = None
            if data is None:   # the board stopped sending
                break
            pending = np.concatenate([pending, np.frombuffer(data, dtype=np.int16)])
            done = False
            while len(pending) >= FRAME:
                frame, pending = pending[:FRAME], pending[FRAME:]
                frames.append(frame)
                event = endpointer.update(frame)
                if event == "speech_start":
                    unit.send("STT_VAD_START")
                elif event == "end":
                    unit.send("STT_VAD_END")
                    done = True
                    break
                elif event == "timeout":
                    return None
            if done:
                break
        if not endpointer.started:
            return None
        return np.concatenate(frames) if frames else None

    WAKE_SOUND_URL = "https://github.com/esphome/home-assistant-voice-pe/raw/dev/sounds/wake_word_triggered.flac"

    async def _wake_sound(self, rate: int) -> np.ndarray | None:
        """The unit's own wake sound (Home Assistant's wake_word_triggered.flac), downloaded once into
        the data folder and decoded with PyAV; None if either fails."""
        cached = getattr(self, "_wake_pcm", "unread")
        if not isinstance(cached, str):
            return cached
        try:
            path = self.j.settings.data_dir / "wake_word_triggered.flac"
            if not path.exists():
                import urllib.request

                def download() -> bytes:
                    with urllib.request.urlopen(self.WAKE_SOUND_URL, timeout=10) as r:  # noqa: S310 - fixed https URL
                        return r.read()

                path.write_bytes(await asyncio.to_thread(download))
            self._wake_pcm = await asyncio.to_thread(decode_audio, path, rate)
        except Exception as exc:
            log.info("Room units: couldn't get the wake sound (%s); using Jarvis's own chimes", exc)
            self._wake_pcm = None
        return self._wake_pcm

    async def listen_again(self, unit: Satellite, interrupted: asyncio.Task | None = None) -> None:
        """Start the unit listening again, after its firmware turned "Hey Jarvis" during an answer
        into just "stop": its own start_va action, which starts listening the way its wake word does.
        (An announcement that starts a conversation did this too, but left formatBCE's firmware
        unable to hear its wake word afterwards.)

        `interrupted` is the conversation that was running when you cut in. It's usually still
        winding down (waiting for his answer to finish playing), so it's ended here; only a
        different, newer conversation means the unit started listening by itself."""
        await asyncio.sleep(0.4)                       # let it finish stopping
        if unit.client is None:
            return
        if unit._run is not None and unit._run is not interrupted and not unit._run.done():
            return                                     # it started a new conversation itself after all
        if interrupted is not None and not interrupted.done():
            interrupted.cancel()                       # the answer you cut off
        start = unit.services.get("start_va")
        if start is None:
            log.warning("[%s] interrupted, but this firmware has no start_va action to listen again (has: %s)",
                        unit.name, ", ".join(unit.services) or "none")
            return
        log.info("[%s] interrupted: listening again", unit.name)
        try:
            done = unit.client.execute_service(start, {})
            if inspect.isawaitable(done):
                await done
        except Exception as exc:
            log.warning("[%s] couldn't start listening again: %s", unit.name, exc)

    async def _end_sound(self, rate: int) -> np.ndarray:
        """The wake sound's instrument playing Jarvis's falling notes (1320 Hz, then 880 Hz), so the
        ending sounds like the start. The wake sound is downloaded once (kept in the data folder) and
        decoded with PyAV, which speech-to-text brings; if either fails, the synthesized falling chime."""
        cached = getattr(self, "_end_pcm", None)
        if cached is not None:
            return cached
        try:
            pcm = await self._wake_sound(rate)
            if pcm is None:
                raise ValueError("no wake sound")
            self._end_pcm = notes_on(pcm, rate)
            log.info("Room units: the end-of-conversation sound is the wake sound's instrument playing "
                     "1320 Hz then 880 Hz (%.2f s; its note was %.0f Hz)", len(self._end_pcm) / rate,
                     pitch_of(last_note(pcm, rate), rate))
        except Exception as exc:
            from .voice.engines import chime

            log.info("Room units: couldn't use the wake sound for the ending (%s); using a falling chime", exc)
            self._end_pcm = chime(rate, closing=True)
        return self._end_pcm

    def _session_over_sound(self, unit: Satellite) -> None:
        if not getattr(self.j.settings, "satellite_end_sound", True) or unit.client is None or unit.player_key is None:
            return
        asyncio.ensure_future(self._play_session_over(unit))

    async def _play_session_over(self, unit: Satellite) -> None:
        """A falling chime when a conversation ends without an answer (you said "stop", or nobody
        spoke and listening timed out): the unit is back to waiting for "Hey Jarvis". The mirror of
        the sound the unit plays itself when it hears the wake word. SATELLITE_END_SOUND=0: off."""
        rate = 24_000
        pcm = await self._end_sound(rate)
        if unit.client is None:
            return
        sid, stream = self.streams.open(rate)
        stream.gain = 1.0          # played as it is (answers are levelled up, not this)
        stream.put(pcm, rate)
        stream.close()
        try:
            _fire(unit.client.media_player_command(unit.player_key, media_url=self.audio_url(unit, sid),
                                                   announcement=True))
        except Exception as exc:
            log.info("[%s] couldn't play the done-listening sound: %s", unit.name, exc)

    async def _answer(self, unit: Satellite, conversation_id: str, heard: str, tts, pcm=None) -> dict:
        """Says the answer; returns when each step finished (time.monotonic()), for the log."""
        from .voice.engines import phrases, trim_silence, with_pause

        times = {"asked": time.monotonic()}
        sid, stream = self.streams.open(getattr(tts, "sample_rate", 0))
        url = self.audio_url(unit, sid)
        playing = False

        def begin(text: str, more_to_come: bool) -> None:
            nonlocal playing
            if playing:
                return
            playing = True
            # Keep listening after every answer, like the phone and the web app (when you say nothing
            # for a few seconds, the conversation ends with the end sound).
            follow = "1" if (not more_to_come and getattr(self.j.settings, "satellite_follow_up", True)) else "0"
            unit.send("INTENT_END", {"conversation_id": conversation_id, "continue_conversation": follow})
            unit.send("TTS_START", {"text": text})
            unit.send("TTS_END", {"url": url})
            unit.send("RUN_END")
            log.info("[%s] his answer is at %s", unit.name, url)

        async def speak(text: str) -> None:
            for words, pause in phrases(text):
                audio, rate = await asyncio.to_thread(tts.synthesize, words)
                if len(audio):
                    stream.put(with_pause(trim_silence(np.asarray(audio, dtype=np.int16), rate), rate, pause), rate)
                    times.setdefault("first_audio", time.monotonic())

        async def notify(text: str) -> None:   # an early part (the briefing): start playing now
            begin(text, more_to_come=True)
            await speak(text)

        try:
            reply = await self.j.brain.respond(heard, session=unit.session, channel="voice", notify=notify, audio=pcm)
            times["replied"] = time.monotonic()
            begin(reply, more_to_come=False)
            await speak(reply)
        finally:
            if not playing:
                begin("", more_to_come=False)
            stream.close()
        return times

    async def announce(self, text: str) -> int:
        """Say something on every connected room unit (reminders, announcements)."""
        units = [u for u in self.units if u.connected and u.client is not None]
        if not units or not text:
            return 0
        from .voice.engines import phrases, trim_silence, with_pause

        _, tts = await self.hub.speech()
        sid, stream = self.streams.open(getattr(tts, "sample_rate", 0))
        for words, pause in phrases(text):
            audio, rate = await asyncio.to_thread(tts.synthesize, words)
            if len(audio):
                stream.put(with_pause(trim_silence(np.asarray(audio, dtype=np.int16), rate), rate, pause), rate)
        stream.close()
        async def one(unit: Satellite) -> bool:
            try:
                await unit.client.send_voice_assistant_announcement_await_response(
                    self.audio_url(unit, sid), 120, text)
                return True
            except Exception as exc:
                log.warning("[%s] couldn't announce: %s", unit.name, exc)
                return False

        return sum(await asyncio.gather(*(one(u) for u in units)))   # every room at once
