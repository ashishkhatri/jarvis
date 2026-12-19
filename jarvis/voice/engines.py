"""Wake word, speech-to-text and text-to-speech engines.

Each is a small class with one job, so they can be swapped (e.g. Whisper on the GPU, Kokoro
instead of Piper) without touching the room session. Heavy libraries are imported only
when an engine is created.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)


# --- wake word ---------------------------------------------------------------
class WakeWordDetector:
    """openWakeWord with its built-in "hey jarvis" model."""

    def __init__(self, model_name: str = "hey_jarvis", threshold: float = 0.5):
        import openwakeword
        from openwakeword.model import Model

        try:  # fetch the pretrained models on first use
            openwakeword.utils.download_models(model_names=[model_name])
        except Exception as exc:  # already present, or offline
            log.debug("openwakeword download skipped: %s", exc)
        self.model = Model(wakeword_models=[model_name], inference_framework="onnx")
        self.threshold = threshold

    def process(self, frame: np.ndarray) -> bool:
        scores = self.model.predict(frame)
        self.last_score = max(scores.values(), default=0.0)
        return self.last_score >= self.threshold

    def reset(self) -> None:
        self.model.reset()


# --- speech to text ------------------------------------------------------------
class Transcriber:
    """faster-whisper. CPU int8 by default; set STT_DEVICE=cuda to use the GPU."""

    def __init__(self, model: str = "small.en", device: str = "cpu", compute_type: str = "int8"):
        from faster_whisper import WhisperModel

        log.info("Loading Whisper %s on %s (%s)...", model, device, compute_type)
        self.model = WhisperModel(model, device=device, compute_type=compute_type)

    vocabulary = None  # callable returning names to bias recognition toward ("Cimi", "Ashish")

    def transcribe(self, audio: np.ndarray) -> str:
        if audio.size == 0:
            return ""
        samples = audio.astype(np.float32) / 32768.0
        names = self.vocabulary() if self.vocabulary else None
        segments, _info = self.model.transcribe(
            samples,
            language="en",
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
            initial_prompt=("Names: " + ", ".join(names) + ".") if names else None,
        )
        kept, dropped = [], []
        for seg in segments:
            text = seg.text.strip()
            if text and _invented(seg):
                log.info("Speech-to-text: dropped %r (no speech %.2f, confidence %.2f): likely made up from noise",
                         text, getattr(seg, "no_speech_prob", 0.0), getattr(seg, "avg_logprob", 0.0))
                dropped.append(text)
                continue
            kept.append(text)
        return Heard(" ".join(kept).strip(), " ".join(dropped))


class Heard(str):
    """What was heard, and what was dropped as made up from noise (for the chat)."""
    def __new__(cls, text: str, dropped: str = ""):
        obj = super().__new__(cls, text)
        obj.dropped = dropped
        return obj


def _invented(seg) -> bool:
    """A segment Whisper made up from noise or silence: by its own measure, probably nobody was
    speaking, or it's not sure of the words; or it's a subtitle credit ("Subs by www...", "Subtitles
    by the Amara.org community"), which it learned from the subtitles it was trained on. A web
    address alone isn't one: you can ask about a website."""
    no_speech = getattr(seg, "no_speech_prob", 0.0) or 0.0
    confidence = getattr(seg, "avg_logprob", 0.0) or 0.0
    if no_speech > 0.5 or (no_speech > 0.3 and confidence < -0.8) or confidence < -1.2:
        return True
    return bool(re.search(r"\b(subs|subtitles|captions|captioning|transcribed|translated|transcription) by\b|amara\.org",
                          seg.text.lower()))


# --- text to speech ------------------------------------------------------------
PIPER_VOICE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/{lang}/{locale}/{name}/{quality}/{voice}{ext}"


def download_piper_voice(voice: str, folder: Path) -> Path:
    """Download e.g. 'en_GB-alan-medium' (.onnx + .onnx.json) into folder; return the .onnx path."""
    folder.mkdir(parents=True, exist_ok=True)
    locale, name, quality = voice.split("-", 2)
    lang = locale.split("_")[0]
    target = folder / f"{voice}.onnx"
    for ext in (".onnx", ".onnx.json"):
        path = folder / f"{voice}{ext}"
        if path.exists():
            continue
        url = PIPER_VOICE_URL.format(lang=lang, locale=locale, name=name, quality=quality, voice=voice, ext=ext)
        log.info("Downloading %s", url)
        urllib.request.urlretrieve(url, path)
    return target


class PiperSpeaker:
    """Piper TTS. Returns int16 mono audio and its sample rate."""

    def __init__(self, voice_path: Path, speed: float = 1.0):
        from piper import PiperVoice

        self.voice = PiperVoice.load(str(voice_path))
        self.sample_rate = int(self.voice.config.sample_rate)
        self.speed = speed
        self.pronunciations = Pronunciations(None)

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        text = self.pronunciations.apply(text.strip())
        if not text:
            return np.zeros(0, dtype=np.int16), self.sample_rate
        parts: list[np.ndarray] = []
        if hasattr(self.voice, "synthesize_stream_raw"):  # piper-tts 1.2
            for raw in self.voice.synthesize_stream_raw(text, length_scale=1.0 / self.speed):
                parts.append(np.frombuffer(raw, dtype=np.int16))
        else:  # piper-tts 1.3+: yields AudioChunk objects
            try:
                from piper import SynthesisConfig

                chunks = self.voice.synthesize(text, syn_config=SynthesisConfig(length_scale=1.0 / self.speed))
            except ImportError:
                chunks = self.voice.synthesize(text)
            for chunk in chunks:
                parts.append(np.asarray(chunk.audio_int16_array, dtype=np.int16).reshape(-1))
        audio = np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)
        return audio, self.sample_rate


class Pronunciations:
    """Word -> how to spell it so the voice says it right, e.g. Ashish -> A-sheesh.

    Stored as JSON in the data folder; Jarvis adds entries when you correct it.
    Re-read on every sentence so changes take effect immediately.
    """

    def __init__(self, path: Path | None):
        self.path = path

    def load(self) -> dict[str, str]:
        if not self.path or not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items()}
        except (json.JSONDecodeError, OSError):
            return {}

    def set(self, word: str, spoken: str) -> None:
        data = self.load()
        data[word.strip()] = spoken.strip()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def apply(self, text: str) -> str:
        for word, spoken in self.load().items():
            text = re.sub(rf"\b{re.escape(word)}\b", spoken, text, flags=re.IGNORECASE)
        return text


# --- Kokoro (natural voice) --------------------------------------------------------
KOKORO_FILES = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}
KOKORO_BRITISH_MALE = ["bm_george", "bm_lewis", "bm_daniel", "bm_fable"]


def download_kokoro(folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    for name, url in KOKORO_FILES.items():
        path = folder / name
        if not path.exists():
            log.info("Downloading %s (one time)", url)
            tmp = path.with_suffix(path.suffix + ".part")
            urllib.request.urlretrieve(url, tmp)
            tmp.replace(path)
    return folder / "kokoro-v1.0.onnx", folder / "voices-v1.0.bin"


class KokoroSpeaker:
    """Kokoro TTS via kokoro-onnx. Returns int16 mono audio at 24 kHz."""

    def __init__(self, folder: Path, voice: str = "bm_george", speed: float = 1.0, lang: str = "en-gb"):
        from kokoro_onnx import Kokoro

        model, voices = download_kokoro(folder)
        self.kokoro = Kokoro(str(model), str(voices))
        self.voice = voice
        self.speed = speed
        self.lang = lang
        self.sample_rate = 24_000
        self.pronunciations = Pronunciations(None)

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        text = self.pronunciations.apply(text.strip())
        if not text:
            return np.zeros(0, dtype=np.int16), self.sample_rate
        samples, rate = self.kokoro.create(text, voice=self.voice, speed=self.speed, lang=self.lang)
        audio = trim_silence(np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0), int(rate))
        self.sample_rate = int(rate)
        return (audio * 32767).astype(np.int16), self.sample_rate


def trim_silence(audio: np.ndarray, rate: int, lead: float = 0.05, tail: float = 0.06) -> np.ndarray:
    """Cut the silence the voice model pads each sentence with, leaving a short lead-in and a
    natural pause after: sentences played back to back then sound like one person talking."""
    loud = np.flatnonzero(np.abs(audio) > 0.01)
    if loud.size == 0:
        return audio
    start = max(0, loud[0] - int(lead * rate))
    end = min(len(audio), loud[-1] + int(tail * rate))
    return audio[start:end]


def make_speaker(settings, voice: str | None = None, speed: float | None = None):
    """Build the configured TTS engine (TTS_ENGINE=kokoro|piper)."""
    voices_dir = settings.data_dir / "voices"
    speed = speed or settings.tts_speed
    if settings.tts_engine == "piper":
        speaker = PiperSpeaker(download_piper_voice(voice or settings.tts_voice, voices_dir), speed=speed)
    else:
        name = voice or settings.tts_voice
        if "-" in name or "_" not in name:  # a Piper voice name left in .env
            log.info("TTS_VOICE=%s isn't a Kokoro voice; using bm_george", name)
            name = "bm_george"
        speaker = KokoroSpeaker(voices_dir, voice=name, speed=speed)
    speaker.pronunciations = Pronunciations(settings.data_dir / "pronunciations.json")
    return speaker


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


_SPEECH_FIXES = [
    (re.compile(r"\b(e)\.g\.", re.IGNORECASE), lambda m: "for example"),
    (re.compile(r"\b(i)\.e\.", re.IGNORECASE), lambda m: "that is"),
    (re.compile(r"\bNos?\.\s*(?=#?\d)"), lambda m: "numbers " if m.group(0).startswith("Nos") else "number "),
    (re.compile(r"\b(Mr|Mrs|Ms|Dr|St|Jr|Sr|vs|etc|Ft|Mt|Gov|Sen|Rep|Gen|Lt|Sgt|Capt|Prof|Ave|Blvd|Rd|"
                r"approx|Jan|Feb|Mar|Apr|Aug|Sept?|Oct|Nov|Dec)\.(?=\s+\S)", re.IGNORECASE), lambda m: m.group(1)),
    (re.compile(r"\b(?:[A-Z]\.){2,}"), lambda m: m.group(0).replace(".", "")),   # U.S., U.K., D.C.
    (re.compile(r"\b(?:[A-Z]\.\s?){2,}(?=[A-Z][a-z])"),                      # initials: J. J. Watt
     lambda m: m.group(0).replace(".", "").replace(" ", "") + " "),
]


_MARKDOWN = [
    (re.compile(r"\*\*|__|`|\*(?=\S)|(?<=\S)\*"), ""),             # bold, italics, code
    (re.compile(r"^\s*#{1,6}\s*", re.M), ""),                       # headings
    (re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+", re.M), ""),           # list markers
    (re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1"),                    # [text](link)
    (re.compile(r"https?://\S+?(?=[.,;:!?)]*(?:\s|$))"), "the link"),
    # Line breaks end sentences; any run of them (a blank line) counts once, and a line that
    # already ends in punctuation keeps it rather than getting a second full stop.
    (re.compile(r"([.!?:;,])?[ \t]*\n\s*"), lambda m: f"{m.group(1)} " if m.group(1) else ". "),
]


def speakable(text: str) -> str:
    """Text as it should be said: no markdown, no dotted abbreviations that read as sentence
    ends, and times, dates, numbers and symbols in words (see spoken.py)."""
    from .spoken import spoken

    for pattern, repl in _MARKDOWN:
        text = pattern.sub(repl, text)
    for pattern, repl in _SPEECH_FIXES:
        text = pattern.sub(repl, text)
    return spoken(text)


def split_sentences(text: str) -> list[str]:
    """Split a reply into sentences so the first one can play while the next is made."""
    # Pieces with no words (a stray "." or a dash) make the voice stutter, so they're dropped.
    return [s.strip() for s in _SENTENCE_END.split(text.strip()) if re.search(r"\w", s)]


# Pauses after a phrase, by how it ends: people pause longer after a question than a comma,
# and longest between paragraphs.
PAUSE = {"?": 0.45, "!": 0.4, ".": 0.35, ":": 0.35, ";": 0.3, ",": 0.25, "": 0.3}
PARAGRAPH_PAUSE = 0.7
LONG_SENTENCE = 200   # characters: a longer sentence is split at a comma, so it's quick to make


FIRST_PIECE = 45   # characters; a longer opening sentence is started at its first comma


def _split_long(sentence: str) -> list[str]:
    """A very long sentence in pieces at commas or semicolons, each under LONG_SENTENCE where
    possible: a short piece is made quickly, so there's no gap waiting for it."""
    pieces: list[str] = []
    rest = sentence
    while len(rest) > LONG_SENTENCE:
        cut = max(rest.rfind(", ", 0, LONG_SENTENCE), rest.rfind("; ", 0, LONG_SENTENCE))
        if cut < 40:  # no sensible place to break
            break
        pieces.append(rest[:cut + 1])
        rest = rest[cut + 2:]
    pieces.append(rest)
    return pieces


def phrases(text: str) -> list[tuple[str, float]]:
    """A reply split into (words to say, pause after), one sentence at a time. Each is made
    while the one before plays, and followed by the pause a person would leave: longer after a
    question than a full stop, longest between paragraphs. (The voice model itself barely pauses
    between sentences, so several in one piece run together.)"""
    out: list[tuple[str, float]] = []
    paragraphs = [p for p in re.split(r"\n\s*\n", text.strip()) if re.search(r"\w", p)]
    for para in paragraphs:
        sentences = split_sentences(speakable(para))
        for si, sentence in enumerate(sentences):
            pieces = _split_long(sentence)
            for pi, piece in enumerate(pieces):
                if pi < len(pieces) - 1:
                    pause = PAUSE[piece.rstrip()[-1:]] if piece.rstrip()[-1:] in PAUSE else PAUSE[","]
                elif si == len(sentences) - 1:
                    pause = PARAGRAPH_PAUSE
                else:
                    pause = PAUSE.get(piece.rstrip()[-1:], PAUSE[""])
                out.append((piece, pause))
    if out:
        out[-1] = (out[-1][0], 0.0)  # nothing after the last words
    # Nothing is heard until the first piece is made, and making it takes time in proportion to
    # its length (about 0.8 s for 30 characters, 2 s for 90 on the server). So a long opening
    # sentence starts at its first comma.
    if out and len(out[0][0]) > FIRST_PIECE:
        first, pause = out[0]
        cut = first.find(", ", 15, 70)
        if cut != -1 and len(first) - cut > 15:
            out[0:1] = [(first[:cut + 1], PAUSE[","]), (first[cut + 2:], pause)]
    return out


def with_pause(audio: np.ndarray, rate: int, seconds: float) -> np.ndarray:
    if seconds <= 0 or audio is None or len(audio) == 0:
        return audio
    return np.concatenate([audio, np.zeros(int(rate * seconds), dtype=audio.dtype)])


def chime(sample_rate: int = 16_000, closing: bool = False) -> np.ndarray:
    """A short two-note 'I'm listening' sound, rising; closing=True: falling, for 'done listening'."""
    def tone(freq: float, seconds: float) -> np.ndarray:
        t = np.arange(int(sample_rate * seconds)) / sample_rate
        env = np.minimum(1.0, np.minimum(t, t[::-1]) * 60)  # quick fade in/out
        return np.sin(2 * np.pi * freq * t) * env

    notes = [tone(1320, 0.08), tone(880, 0.10)] if closing else [tone(880, 0.08), tone(1320, 0.10)]
    wave = np.concatenate(notes) * 0.25
    return (wave * 32767).astype(np.int16)
