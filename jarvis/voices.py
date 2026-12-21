"""Telling voices apart: who in the household is talking.

Speaker embeddings come from sherpa-onnx (k2-fsa's speech toolkit) with one of its pretrained
English speaker models, downloaded once into the data folder. A voice is learned from a few
things the person says ("learn my voice, I'm Julie", then three sentences); each turn's audio is
then compared with what's been learned (cosine similarity of the embeddings).

- A short answer ("yes") is too little to go on, so it's taken as whoever spoke last in that
  conversation, within a couple of minutes.
- Confident matches on longer speech are kept too (up to MAX_SAMPLES per person), so a voice is
  recognised better over time and across rooms and the phone.
"""

from __future__ import annotations

import logging
import time
import urllib.request
from dataclasses import dataclass

import numpy as np

from . import people

log = logging.getLogger(__name__)

RATE = 16000
MODELS = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
CANDIDATES = (   # English speaker models in sherpa-onnx's releases; the first that downloads is used
    "wespeaker_en_voxceleb_resnet34_LM.onnx",
    "wespeaker_en_voxceleb_resnet34.onnx",
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
    "nemo_en_titanet_small.onnx",
)
MIN_SECONDS = 1.0        # shorter than this: not enough to recognise anyone
LEARN_SECONDS = 1.5      # a sample to learn from
SAMPLES_TO_LEARN = 4     # what they said when asking, plus three more
MAX_SAMPLES = 20
CARRY_SECONDS = 120      # a short answer is the last speaker's, within this long
KEEP_ABOVE = 0.15        # a match this far above the threshold is kept as another sample



@dataclass
class Learning:
    name: str
    left: int


class Voices:
    def __init__(self, memory, settings):
        self.memory = memory
        self.settings = settings
        self._extractor = None
        import threading

        self._loading = threading.Lock()   # one download at a time (start-up and a first turn)
        self.learning: dict[str, Learning] = {}              # session -> whose voice is being learned
        self.awaiting_name: dict[str, str] = {}              # session -> address, after "what's your name?"
        self._last: dict[str, tuple[people.Person, float]] = {}   # session -> (speaker, when)
        import threading

        def warm() -> None:   # download and load the model now, not during someone's first turn
            try:
                self._model()
            except Exception as exc:
                log.warning("Voices: the speaker model isn't ready (%s); Jarvis can't tell voices apart", exc)
        threading.Thread(target=warm, daemon=True, name="voices-warm").start()

    # --- the model ------------------------------------------------------------------
    def _model(self):
        with self._loading:
            return self._load()

    def _load(self):
        if self._extractor is not None:
            return self._extractor
        import sherpa_onnx

        folder = self.settings.data_dir / "speaker-model"
        folder.mkdir(parents=True, exist_ok=True)
        have = [folder / n for n in CANDIDATES if (folder / n).exists()]
        if not have:
            for name in CANDIDATES:
                try:
                    urllib.request.urlretrieve(MODELS + name, folder / (name + ".part"))
                    (folder / (name + ".part")).rename(folder / name)
                    log.info("Voices: downloaded the speaker model %s", name)
                    have = [folder / name]
                    break
                except Exception as exc:
                    log.info("Voices: couldn't download %s (%s)", name, exc)
        if not have:
            raise RuntimeError("no speaker model could be downloaded")
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(have[0]), num_threads=2)
        if not config.validate():
            raise RuntimeError(f"the speaker model {have[0].name} isn't usable")
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        log.info("Voices: using %s", have[0].name)
        return self._extractor

    def embed(self, pcm: np.ndarray) -> np.ndarray:
        extractor = self._model()
        stream = extractor.create_stream()
        stream.accept_waveform(sample_rate=RATE, waveform=(np.asarray(pcm, dtype=np.float32) / 32768.0))
        stream.input_finished()
        vec = np.asarray(extractor.compute(stream), dtype=np.float32)
        return vec / (np.linalg.norm(vec) or 1.0)

    # --- what's been learned ----------------------------------------------------------
    def known(self) -> bool:
        return bool(self.memory._query("SELECT 1 FROM voice_samples LIMIT 1"))

    def _samples(self) -> dict[str, list[np.ndarray]]:
        out: dict[str, list[np.ndarray]] = {}
        for r in self.memory._query("SELECT person, vec FROM voice_samples"):
            out.setdefault(r["person"], []).append(np.frombuffer(r["vec"], dtype=np.float32))
        return out

    def add_sample(self, name: str, pcm: np.ndarray, vec: np.ndarray | None = None) -> None:
        from datetime import datetime, timezone

        vec = self.embed(pcm) if vec is None else vec
        self.memory._exec("INSERT INTO voice_samples(person, vec, seconds, created) VALUES (?, ?, ?, ?)",
                          (name, vec.astype(np.float32).tobytes(), len(pcm) / RATE,
                           datetime.now(timezone.utc).isoformat(timespec="seconds")))
        extra = self.memory._query("SELECT id FROM voice_samples WHERE person=? ORDER BY id DESC LIMIT -1 OFFSET ?",
                                   (name, MAX_SAMPLES))
        for r in extra:   # the oldest go once there are enough
            self.memory._exec("DELETE FROM voice_samples WHERE id=?", (r["id"],))

    def forget(self, name: str) -> bool:
        gone = self.memory._exec("DELETE FROM voice_samples WHERE lower(person)=lower(?)", (name,)).rowcount
        return gone > 0

    # --- each turn --------------------------------------------------------------------
    def identify(self, pcm: np.ndarray, session: str) -> tuple[people.Person, float | None]:
        """Who said this: a person Jarvis knows, or an unknown voice. The score is the best
        similarity (None when the audio was too short and the last speaker was assumed)."""
        seconds = len(pcm) / RATE
        last = self._last.get(session)
        if seconds < MIN_SECONDS:
            if last and time.monotonic() - last[1] < CARRY_SECONDS:
                return last[0], None
            return people.unknown_person(self.memory), None
        vec = self.embed(pcm)
        best, score = None, -1.0
        for name, vecs in self._samples().items():
            s = float(max(np.dot(v, vec) for v in vecs))
            if s > score:
                best, score = name, s
        threshold = getattr(self.settings, "voice_match", 0.5)
        person = people.person_named(self.memory, best) if best and score >= threshold else None
        if person is None:
            person = people.unknown_person(self.memory)
        else:
            if score >= threshold + KEEP_ABOVE and seconds >= LEARN_SECONDS:
                self.add_sample(person.name, pcm, vec)   # recognised clearly: learn from it too
        self._last[session] = (person, time.monotonic())
        return person, score

    def start_learning(self, session: str, name: str, pcm: np.ndarray | None) -> int:
        """Begin learning someone's voice; what they just said is the first sample. Returns how
        many more samples are needed."""
        have = 0
        if pcm is not None and len(pcm) / RATE >= LEARN_SECONDS:
            self.add_sample(name, pcm)
            have = 1
        left = SAMPLES_TO_LEARN - have
        self.learning[session] = Learning(name, left)
        return left

    def learn(self, session: str, pcm: np.ndarray) -> tuple[str, int]:
        """A sample while learning: (whose, how many more are needed; -1 = too short, again)."""
        state = self.learning[session]
        if len(pcm) / RATE < LEARN_SECONDS:
            return state.name, -1
        self.add_sample(state.name, pcm)
        state.left -= 1
        if state.left <= 0:
            self.learning.pop(session, None)
            person = people.person_named(self.memory, state.name)
            if person is not None:
                self._last[session] = (person, time.monotonic())
        return state.name, max(state.left, 0)


def make_voices(memory, settings) -> Voices | None:
    """Voices, if sherpa-onnx is installed (it comes with the voice packages)."""
    try:
        import sherpa_onnx  # noqa: F401
    except ImportError:
        log.info("Voices: sherpa-onnx isn't installed, so Jarvis can't tell voices apart")
        return None
    return Voices(memory, settings)


def register_voice_tools(registry, brain) -> None:
    @registry.register(
        "learn_voice",
        "Learn the voice of whoever is talking, so you know who's speaking from then on (their own "
        "calendar, their own memory, how to address them). Use when someone asks you to learn or "
        "recognise their voice. Give their name, and for anyone other than the user, how to address "
        "them (\"ma'am\", \"sir\", or their name); ask if you don't know. They then say a few sentences.",
        {"type": "object", "properties": {
            "name": {"type": "string", "description": "Their first name"},
            "address": {"type": "string", "description": "How to address them, e.g. ma'am"}},
         "required": ["name"]},
    )
    def learn_voice(ctx, name: str, address: str = "") -> str:
        voices = brain.voices
        if voices is None:
            return "Error: voice recognition isn't installed on this server (sherpa-onnx)."
        audio = people.AUDIO.get()
        if audio is None:
            return ("Error: you need to hear them to learn a voice. Ask them to say it on a room unit "
                    "or in the phone app, not typed.")
        return _start(brain, ctx.session, audio, name, _clean_address(address))

    @registry.register(
        "forget_voice",
        "Forget someone's voice (they can teach it again with learn_voice).",
        {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
    )
    def forget_voice(ctx, name: str) -> str:
        who = people.current()
        if brain.voices is not None and brain.voices.known() and who is not None and not who.known:
            return "Not done: you don't recognise this voice, so you can't forget anyone's voice for them."
        if brain.voices is None or not brain.voices.forget(name):
            return f"You don't know {name}'s voice."
        return f"Forgot {name}'s voice."


# --- asking Jarvis to learn a voice (a direct command, not up to the model) -----------
import re as _re

_NAME = r"(?P<name>[a-z][a-z'-]{0,20}(?: [a-z][a-z'-]{0,20})?)"
_ADDR = r"(?:[, ]+(?:and |please )*(?:call me|address me as) (?P<addr>[a-z' .-]{2,20}))?"
# Asked anywhere in what was said: "learn my voice", "can you recognise my voice", "save this voice"...
_LEARN = _re.compile(r"\b(?:learn|remember|recogni[sz]e|get to know|save|know) (?:my|this|our) voice\b", _re.I)
_SAYS_NAME = _re.compile(r"\b(?:i'?m|i am|this is|my name is|it'?s|name'?s) (?P<name>[a-z][a-z'-]{1,20})\b", _re.I)
_SAYS_ADDR = _re.compile(r"\b(?:call me|address me as) (?P<addr>[a-z']{2,12}(?: [a-z']{2,12})?)", _re.I)
_NOT_NAMES = {"here", "back", "ready", "sorry", "fine", "good", "done", "trying", "asking", "the", "a", "not",
              "going", "just", "so", "also", "still", "your", "my", "me", "him", "her", "them", "it", "that"}
_CALL_ME = _re.compile(r"^(?:please )?(?:call me|address me as) (?P<addr>[a-z' .-]{2,20})$", _re.I)
_ONLY_NAME = _re.compile(r"^(?:(?:i'?m|i am|this is|it'?s|my name is) )?" + _NAME + _ADDR + r"$", _re.I)


def _name_in(text: str) -> str | None:
    for m in _SAYS_NAME.finditer(text):
        if m["name"].lower() not in _NOT_NAMES:
            return m["name"]
    return None


def _address_in(text: str) -> str:
    m = _SAYS_ADDR.search(text)
    return _clean_address(m["addr"].strip(" .,!")) if m else ""


def _clean_address(addr: str | None) -> str:
    """'ma'am', 'sir', 'miss' stay lowercase; a name is capitalised."""
    a = " ".join((addr or "").replace(".", "").split()).lower().replace("maam", "ma'am")
    return a if a in ("sir", "ma'am", "madam", "miss", "") else a.title()


def voice_command(brain, text: str, session: str, audio) -> str | None:
    """'Learn my voice, I'm Julie (, call me ma'am)', 'call me ma'am', and the name when Jarvis
    asked for it. Returns the reply, or None when it isn't one of these."""
    from .intents import _core

    voices = brain.voices
    core = _core(text)
    if session in getattr(voices, "awaiting_name", {}) if voices else False:
        m = _ONLY_NAME.match(core)
        addr = voices.awaiting_name.pop(session)
        if m:
            return _start(brain, session, audio, m["name"], _clean_address(m["addr"]) or addr)
        return None   # not a name after all: carry on normally
    if _LEARN.search(text):
        if voices is None:
            return "I can't learn voices on this server yet: voice recognition isn't installed."
        if audio is None:
            return "I need to hear you to learn your voice. Ask me on a room unit or the phone."
        name = _name_in(text)
        addr = _address_in(text)
        if not name:
            who = people.current()
            if who is not None and who.known:
                name = who.name   # relearning: more samples of a voice he already knows
            else:
                voices.awaiting_name[session] = addr
                return "Of course. What's your name?"
        return _start(brain, session, audio, name, addr)
    m = _CALL_ME.match(core)
    if m:
        who = people.current()
        if who is None or not who.known:
            return None
        if who.owner:
            return f"I address you as {brain.settings.user_name}; that's the JARVIS_USER_NAME setting."
        addr = _clean_address(m["addr"])
        people.save_person(brain.memory, who.name, addr)
        return f"Of course, {addr}."
    return None


def _start(brain, session: str, audio, name: str, addr: str) -> str:
    voices = brain.voices
    existing = people.person_named(brain.memory, name)
    who = people.current()
    taken = existing is not None and brain.memory._query(
        "SELECT 1 FROM voice_samples WHERE lower(person)=lower(?) LIMIT 1", (existing.name,))
    if taken and (who is None or not who.known or who.name.lower() != existing.name.lower()):
        # Someone's voice is already learned and this doesn't sound like them: no claiming to be them.
        return (f"I already know {existing.name}'s voice, and this doesn't sound like {existing.name}. "
                f"If that's wrong, {existing.name} can ask me to forget their voice and teach it again.")
    person = people.save_person(brain.memory, name, addr or (existing.address if existing else ""))
    try:
        left = voices.start_learning(session, person.name, audio)
    except Exception as exc:
        log.exception("Couldn't start learning a voice")
        return f"I couldn't learn voices just now: {exc}."
    to = brain.settings.user_name if person.owner else (person.address or person.name)
    return (f"Of course, {to}. Say {left} sentences for me, one at a time. Anything at all." if left > 1
            else f"Of course, {to}. One more sentence, please.")
