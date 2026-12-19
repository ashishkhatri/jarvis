"""Voice session tests with synthetic audio and fake engines (no mic, models or sound card)."""

from __future__ import annotations

import asyncio

import numpy as np

from jarvis.voice import FRAME_SAMPLES
from jarvis.voice.endpoint import AudioEndpoint
from jarvis.voice.endpointer import Endpointer, frame_dbfs
from jarvis.voice.engines import chime, split_sentences
from jarvis.voice.session import IDLE, FOLLOWUP, RoomSession, strip_wake_phrase

rng = np.random.default_rng(0)
WAKE_MARK = 7777


def quiet(n):
    return [(rng.normal(0, 20, FRAME_SAMPLES)).astype(np.int16) for _ in range(n)]


def loud(n):
    return [(rng.normal(0, 3000, FRAME_SAMPLES)).astype(np.int16) for _ in range(n)]


def wake_frame():
    f = loud(1)[0]
    f[0] = WAKE_MARK
    return f


class FakeEndpoint(AudioEndpoint):
    def __init__(self, frames):
        self.name = "test"
        self._frames = frames
        self.played = []
        self.states = []

    async def frames(self):
        for f in self._frames:
            yield f

    async def play(self, audio, sample_rate):
        self.played.append((len(audio), sample_rate))

    async def set_state(self, state):
        self.states.append(state)


class FakeWake:
    def process(self, frame):
        return int(frame[0]) == WAKE_MARK

    def reset(self):
        pass


class FakeSTT:
    def __init__(self, texts):
        self.texts = list(texts)
        self.lengths = []

    def transcribe(self, audio):
        self.lengths.append(len(audio))
        return self.texts.pop(0)


class FakeTTS:
    def __init__(self):
        self.spoken = []

    def synthesize(self, text):
        self.spoken.append(text)
        return np.zeros(100, dtype=np.int16), 22050


class FakeBrain:
    def __init__(self, replies):
        self.replies = list(replies)
        self.heard = []

    async def respond(self, text, session, channel, notify=None):
        assert channel == "voice" and session == "room:test"
        self.heard.append(text)
        return self.replies.pop(0)


def run_session(frames, texts, replies):
    ep = FakeEndpoint(frames)
    stt, tts, brain = FakeSTT(texts), FakeTTS(), FakeBrain(replies)
    s = RoomSession(ep, brain, FakeWake(), stt, tts, listen_timeout=3.0, followup_seconds=2.0)
    asyncio.run(s.run())
    return s, ep, stt, tts, brain


def test_full_conversation_with_followup():
    frames = (
        quiet(20) + [wake_frame()] + loud(15) + quiet(12)   # "Hey Jarvis, what time is it?"
        + quiet(3) + loud(10) + quiet(12)                    # follow-up, no wake word
        + quiet(30)                                          # silence -> back to idle
    )
    s, ep, stt, tts, brain = run_session(
        frames,
        texts=["Hey Jarvis, what time is it?", "And tomorrow's weather?"],
        replies=["It's half past three, sir. Anything else?", "Rain, I'm afraid."],
    )
    assert brain.heard == ["what time is it?", "And tomorrow's weather?"]
    # Reply split into sentences for streaming.
    assert tts.spoken == ["It's half past three, sir.", "Anything else?", "Rain, I'm afraid."]
    # Chime, then 2 sentences, then 1 sentence.
    assert ep.played[0][1] == 16_000 and len(ep.played) == 4
    assert s.state == IDLE
    # Follow-up audio includes the frames just before speech started (not clipped).
    assert stt.lengths[1] >= 10 * FRAME_SAMPLES


def test_wake_then_silence_times_out():
    frames = quiet(20) + [wake_frame()] + quiet(60)
    s, ep, stt, tts, brain = run_session(frames, texts=["Hey Jarvis."], replies=[])
    assert brain.heard == [] and s.state == IDLE
    assert "idle" in ep.states[-1]


def test_question_in_one_breath_with_wake_word():
    # Everything said before the wake word fired; nothing after. Still answered.
    frames = quiet(20) + loud(4) + [wake_frame()] + quiet(60)
    s, ep, stt, tts, brain = run_session(frames, texts=["Hey Jarvis what time is it"], replies=["Four o'clock, sir."])
    assert brain.heard == ["what time is it"] and tts.spoken == ["Four o'clock, sir."]


def test_dismissal_does_not_reach_brain():
    frames = quiet(20) + [wake_frame()] + loud(8) + quiet(12) + quiet(5)
    s, ep, stt, tts, brain = run_session(frames, texts=["Hey Jarvis, never mind."], replies=[])
    assert brain.heard == [] and s.state == IDLE


def test_no_wake_word_no_listening():
    frames = quiet(10) + loud(20) + quiet(10)  # talking without the wake word
    s, ep, stt, tts, brain = run_session(frames, texts=[], replies=[])
    assert stt.lengths == [] and ep.played == []


def test_stays_in_followup_until_timeout():
    frames = quiet(20) + [wake_frame()] + loud(10) + quiet(12) + quiet(5)  # ends before follow-up timeout
    s, *_ = run_session(frames, texts=["Hello"], replies=["Good afternoon, sir."])
    assert s.state == FOLLOWUP


def test_endpointer_events():
    e = Endpointer(silence_seconds=0.8)
    e.reset(no_speech_timeout=5.0)
    events = [e.update(f) for f in loud(5) + quiet(11)]
    assert events.count("speech_start") == 1 and events[-1] == "end"


def test_a_long_request_isnt_cut_off():
    # Dec 15: a long spoken request was cut off mid-sentence. Turns ran at most 20 s, and any
    # 0.8 s pause ended them. Now: up to 60 s, and once you've talked a while a pause to think
    # (up to 1.6 s) doesn't end it. A short command still ends at 0.8 s.
    from jarvis.voice.session import FRAME_SECONDS
    def turn(frames):
        e = Endpointer()
        e.reset(no_speech_timeout=5.0)
        for i, f in enumerate(frames):
            if e.update(f) == "end":
                return i, e.ended_by
        return None, ""
    sec = lambda s: round(s / FRAME_SECONDS)
    # A 30-second request with a few thinking pauses of ~1.2 s: all of it is one turn.
    talk = (loud(sec(8)) + quiet(sec(1.2))) * 3 + loud(sec(6)) + quiet(sec(2))
    at, why = turn(talk)
    assert at is not None and at >= sec(30) and "1.6 s pause" in why
    assert turn(loud(sec(70)))[1] == "the 60 s length limit"
    at, why = turn(loud(sec(1.5)) + quiet(sec(2)))                 # "what time is it": quick
    assert at < sec(2.4) and "0.8 s pause" in why


def test_levels_and_helpers():
    assert frame_dbfs(loud(1)[0]) > -30 > frame_dbfs(quiet(1)[0])
    assert strip_wake_phrase("Hey Jarvis, lights off") == "lights off"
    assert strip_wake_phrase("Okay Jarvis what's up") == "what's up"
    assert strip_wake_phrase("Tell Jarvis nothing") == "Tell Jarvis nothing"
    assert split_sentences("One. Two? Three!") == ["One.", "Two?", "Three!"]
    assert chime().dtype == np.int16 and len(chime()) > 0


def test_short_noise_in_followup_keeps_conversation_open():
    frames = (
        quiet(20) + [wake_frame()] + loud(10) + quiet(12)   # first question
        + quiet(3) + loud(2) + quiet(12)                      # a click: 0.16 s, not speech
        + quiet(3) + loud(10) + quiet(12)                     # real follow-up
        + quiet(30)
    )
    s, ep, stt, tts, brain = run_session(frames, texts=["Hello", "And another thing"],
                                         replies=["Good afternoon, sir.", "Yes, sir?"])
    assert brain.heard == ["Hello", "And another thing"]
    assert len(stt.lengths) == 2  # the click was never sent to Whisper


def test_empty_transcript_in_followup_keeps_listening():
    frames = (
        quiet(20) + [wake_frame()] + loud(10) + quiet(12)
        + quiet(3) + loud(6) + quiet(12)      # long enough to count, but Whisper finds no words
        + quiet(3) + loud(10) + quiet(12)     # real follow-up
        + quiet(30)
    )
    s, ep, stt, tts, brain = run_session(frames, texts=["Hello", "", "What time is it"],
                                         replies=["Good afternoon, sir.", "Three o'clock, sir."])
    assert brain.heard == ["Hello", "What time is it"]


def test_greeting_spoken_once_ready():
    ep = FakeEndpoint(quiet(5))
    tts = FakeTTS()
    s = RoomSession(ep, FakeBrain([]), FakeWake(), FakeSTT([]), tts, greeting="All systems are online.")
    asyncio.run(s.run())
    assert tts.spoken == ["All systems are online."] and ep.states[0] == "speaking"


def test_announcement_waits_for_idle_then_listens_for_reply():
    frames = quiet(20) + [wake_frame()] + loud(10) + quiet(12) + quiet(30) + quiet(3) + loud(8) + quiet(12) + quiet(30)
    ep = FakeEndpoint(frames)
    tts, brain = FakeTTS(), FakeBrain(["Good afternoon, sir.", "You're welcome, sir."])
    s = RoomSession(ep, brain, FakeWake(), FakeSTT(["Hello", "Thanks"]), tts, listen_timeout=3.0, followup_seconds=2.0)

    async def go():
        await s.announce("A reminder: check the oven.")  # queued before anything happens
        await s.run()

    asyncio.run(go())
    # Spoken first (room idle), then the user could reply without the wake word.
    assert tts.spoken[0] == "A reminder: check the oven."
    assert brain.heard[0] == "Hello"


def test_speakable_keeps_times_in_one_sentence():
    from jarvis.voice.engines import speakable
    text = speakable("I'll remind you at 9:30 a.m. Monday through Friday. See Dr. Smith, e.g. at 3 p.m.")
    assert text == "I'll remind you at nine thirty AM Monday through Friday. See Dr Smith, for example at three PM."
    assert split_sentences(text) == ["I'll remind you at nine thirty AM Monday through Friday.",
                                     "See Dr Smith, for example at three PM."]


def test_speakable_strips_markdown():
    from jarvis.voice.engines import speakable
    out = speakable("Your agenda:\n\n1.  **Today (Thu):** Stand-up on Zoom\n2. *Lunch* at https://x.y/z")
    assert "*" not in out and "\n" not in out and "1." not in out and "http" not in out
    assert out.startswith("Your agenda: Today (Thu): Stand-up on Zoom. Lunch at the link")


class DuplexEndpoint(AudioEndpoint):
    """A headset-like room: the mic stays live while speaking, and playback can be cut off."""

    full_duplex = True

    def __init__(self, frames, during_speech):
        self.name = "test"
        self.q: asyncio.Queue = asyncio.Queue()
        for f in frames:
            self.q.put_nowait(f)
        self.during_speech = list(during_speech)  # frames "said" while Jarvis talks
        self.played, self.states, self.stopped = [], [], 0
        self._stop = asyncio.Event()

    async def frames(self):
        while True:
            f = await self.q.get()
            if f is None:
                return
            yield f

    async def next_frame(self):
        return await self.q.get()

    async def play(self, audio, sample_rate):
        self.played.append((len(audio), sample_rate))
        if sample_rate == 16_000:  # the chime
            return
        if self.during_speech:
            for f in self.during_speech:
                self.q.put_nowait(f)
            self.during_speech = []
            self._stop.clear()
            try:
                await asyncio.wait_for(self._stop.wait(), 2)  # a long sentence, unless cut off
            except asyncio.TimeoutError:
                pass

    async def stop_playback(self):
        self.stopped += 1
        self._stop.set()

    async def set_state(self, state):
        self.states.append(state)
        if state == "listening" and self.states.count("listening") == 3:
            self.q.put_nowait(None)  # end the test after the second answer


def test_wake_word_interrupts_long_reply():
    first = [wake_frame()] + loud(8) + quiet(14)
    barge = [wake_frame()] + loud(8) + quiet(14)
    ep = DuplexEndpoint(first, barge)
    tts = FakeTTS()
    brain = FakeBrain(["Well, sir, it's a long story. It began in 1984. Then there was more.", "Righto."])
    s = RoomSession(ep, brain, FakeWake(), FakeSTT(["tell me a story", "stop, what's the time"]), tts,
                    listen_timeout=3.0, followup_seconds=0.5)
    asyncio.run(asyncio.wait_for(s.run(), 10))
    assert ep.stopped == 1 and s.interruptions == 1
    assert brain.heard == ["tell me a story", "stop, what's the time"]
    assert "Then there was more." not in tts.spoken      # cut off after the first sentence
    assert tts.spoken[-1] == "Righto."


def test_paused_room_ignores_wake_word():
    class P:
        paused = True
        reason = "Zoom.exe"

        def check(self):
            return None

    frames = [wake_frame()] + loud(8) + quiet(14)
    ep = FakeEndpoint(frames)
    brain = FakeBrain([])
    s = RoomSession(ep, brain, FakeWake(), FakeSTT([]), FakeTTS(), pause=P())
    asyncio.run(s.run())
    assert brain.heard == [] and s.state == IDLE


def test_whisper_hallucinations_are_ignored():
    from jarvis.voice.session import is_hallucination
    assert is_hallucination("Thanks for watching.") and is_hallucination(" you")
    assert not is_hallucination("Thank you, Jarvis") and not is_hallucination("watch the oven")


def test_blank_lines_between_sentences_dont_make_empty_sentences():
    from jarvis.voice.engines import speakable
    text = speakable("Tomorrow's drier, low of forty-four.\n\nAs for your week: nothing today.\n\n\nAnything else?")
    assert text == "Tomorrow's drier, low of forty-four. As for your week: nothing today. Anything else?"
    assert split_sentences(text) == ["Tomorrow's drier, low of forty-four.", "As for your week: nothing today.",
                                     "Anything else?"]
    assert split_sentences("Right. . — . Done.") == ["Right.", "Done."]


def test_abbreviations_dont_split_sentences():
    from jarvis.voice.engines import speakable, split_sentences
    say = lambda t: split_sentences(speakable(t))
    assert say("Wake Forest got a No. 4 CFP seed and a bye over Texas.") == [
        "Wake Forest got a number four CFP seed and a bye over Texas."]
    assert say("Kickoff is Dec. 14 at 3 p.m. in Arlington.") == ["Kickoff is December fourteenth at three PM in Arlington."]
    assert say("J. J. Watt visited the U.S. Capitol.") == ["JJ Watt visited the US Capitol."]
    assert say("Sen. Cruz spoke at Ft. Bend County.") == ["Sen Cruz spoke at Ft Bend County."]
    assert say("The answer is no. Then we go.") == ["The answer is no.", "Then we go."]


def test_jarvis_hearing_himself_is_ignored():
    from jarvis.voice.session import is_own_echo
    said = "The Texans won twenty four to ten, sir. Anything else?"
    assert is_own_echo("anything else", said)
    assert is_own_echo("won twenty four to ten sir", said)
    assert not is_own_echo("what about the Rockets", said)
    assert not is_own_echo("yes", said)


def test_tap_to_talk_listens_without_the_wake_word():
    # The phone's mic button: no "Hey Jarvis", just a tap, then the question.
    frames = quiet(5) + loud(15) + quiet(12) + quiet(30)
    ep = FakeEndpoint(frames)
    stt, tts, brain = FakeSTT(["What's the weather?"]), FakeTTS(), FakeBrain(["Sunny, sir."])
    s = RoomSession(ep, brain, FakeWake(), stt, tts, listen_timeout=3.0, followup_seconds=2.0)
    assert s.wake_now()
    asyncio.run(s.run())
    assert brain.heard == ["What's the weather?"] and tts.spoken == ["Sunny, sir."]
    assert "listening" in ep.states and s.state == IDLE


def test_a_locked_phone_conversation_tells_the_brain_no_spoken_approvals():
    class Brain(FakeBrain):
        async def respond(self, text, session, channel, notify=None, voice_approval=True):
            self.approval = voice_approval
            return await super().respond(text, session, channel, notify)
    frames = quiet(5) + loud(15) + quiet(12) + quiet(30)
    ep = FakeEndpoint(frames)
    brain = Brain(["Done."])
    s = RoomSession(ep, brain, FakeWake(), FakeSTT(["unlock the front door"]), FakeTTS(),
                    listen_timeout=3.0, followup_seconds=2.0)
    assert s.wake_now(locked=True)
    asyncio.run(s.run())
    assert brain.approval is False and s.voice_approval is True   # back to normal once it's over


def test_a_tap_keeps_the_first_words_and_plays_no_chime():
    # Dec 14: "when is Tiger's medicine due" was heard as "Tiger's medicine Dew". The phone held
    # its mic back while the chime played, and the tap threw away the moment before listening.
    from jarvis.voice.session import FRAME_SAMPLES
    frames = loud(10) + loud(10) + quiet(12) + quiet(30)   # talking from the moment of the tap
    ep = FakeEndpoint(frames)
    stt = FakeSTT(["when is Tiger's medicine due"])
    s = RoomSession(ep, FakeBrain(["8:29 AM, sir."]), FakeWake(), stt, FakeTTS(),
                    listen_timeout=3.0, followup_seconds=2.0)
    assert s.wake_now()
    asyncio.run(s.run())
    assert stt.lengths[0] >= 20 * FRAME_SAMPLES      # the first frame and everything after it
    from jarvis.voice.engines import chime
    assert (len(chime()), 16_000) not in ep.played                    # no chime


def test_a_long_opening_sentence_starts_at_its_first_comma():
    from jarvis.voice.engines import phrases
    out = phrases("It's 62 degrees and partly cloudy in Pearland right now, feeling like 56 degrees. Today's high is 62.")
    assert out[0][0] == "It's sixty-two degrees and partly cloudy in Pearland right now,"
    assert out[1][0].startswith("feeling like fifty-six degrees")
    assert phrases("I'll remind you at 4 PM to call the vet, sir.")[0][0].endswith("the vet, sir.")  # short tail: kept whole


class LengthSTT:
    """Says how much audio it was given, so a test can tell which transcription was used."""
    def __init__(self):
        self.lengths = []

    def transcribe(self, audio):
        self.lengths.append(len(audio))
        return f"heard {len(audio) // FRAME_SAMPLES} frames"


def _talk(frames):
    ep = FakeEndpoint(frames)
    stt, brain = LengthSTT(), FakeBrain(["Very good, sir."] * 3)
    s = RoomSession(ep, brain, FakeWake(), stt, FakeTTS(), listen_timeout=3.0, followup_seconds=2.0)
    asyncio.run(s.run())
    return stt, brain


def test_speech_to_text_starts_during_the_pause_and_is_used():
    # wake word, 15 frames of speech, then quiet: transcription starts 3 frames into the pause,
    # once only, and that is what's answered (the rest of the pause is quiet, so nothing's lost)
    stt, brain = _talk(quiet(20) + [wake_frame()] + loud(15) + quiet(12) + quiet(30))
    assert len(stt.lengths) == 1
    assert brain.heard == [f"heard {stt.lengths[0] // FRAME_SAMPLES} frames"]
    assert stt.lengths[0] < (1 + 15 + 12) * FRAME_SAMPLES     # made before the pause was over


def test_carrying_on_after_a_short_pause_drops_the_early_guess():
    # speech, a 4-frame pause (long enough to start early, too short to end), more speech, then the end
    stt, brain = _talk(quiet(20) + [wake_frame()] + loud(10) + quiet(4) + loud(10) + quiet(12) + quiet(30))
    assert len(stt.lengths) == 2                                # the dropped guess, then the real one
    assert stt.lengths[1] > stt.lengths[0] + 10 * FRAME_SAMPLES  # the answer includes the second part
    assert brain.heard == [f"heard {stt.lengths[1] // FRAME_SAMPLES} frames"]


def test_dismissals():
    from jarvis.voice.session import is_dismissal
    for said in ("Never mind.", "stop", "Jarvis, that's all", "Stop listening.", "That'll be all, Jarvis",
                 "Thank you, Jarvis.", "thanks", "OK, thanks."):
        assert is_dismissal(said), said
    for said in ("stop the music", "never mind the dentist, what's the weather", "thanks for that, what's tomorrow"):
        assert not is_dismissal(said), said


def test_stock_phrases_heard_in_noise_are_dropped_however_long():
    from jarvis.voice.session import is_hallucination
    for said in ("Thank you for watching.", "Sir.", "you", "Thanks for watching!", "Bye bye."):
        assert is_hallucination(said), said
    for said in ("Yes, sir.", "What time is it?", "Thank you.", "So what's the weather?"):
        assert not is_hallucination(said), said


def test_segments_whisper_made_up_from_noise_are_dropped():
    from jarvis.voice.engines import _invented

    class Seg:
        def __init__(self, text, no_speech, logprob):
            self.text, self.no_speech_prob, self.avg_logprob = text, no_speech, logprob

    assert _invented(Seg(" Subs by www.zeoranger.co.uk", 0.1, -0.4))        # a subtitle credit
    assert not _invented(Seg(" What is www.zioranger.co.uk?", 0.1, -0.4))  # asking about a website
    assert _invented(Seg(" Subtitles by the Amara.org community", 0.1, -0.4))
    assert _invented(Seg(" Thank you for watching.", 0.7, -0.5))           # probably no speech
    assert _invented(Seg(" Sir.", 0.35, -0.95))                             # unsure and maybe no speech
    assert not _invented(Seg(" What time is it?", 0.02, -0.25))            # you, clearly
    assert not _invented(Seg(" Remind me to call the vet at 4 PM.", 0.1, -0.6))


def test_speech_is_decided_by_silero_not_loudness():
    # A loud non-speech noise (fan, TV hiss) mustn't count as talking: the detector decides,
    # the level doesn't.
    calls = []
    never = lambda f: calls.append(f) or False
    e = Endpointer(is_speech=never)
    e.reset(no_speech_timeout=1.0)
    events = [e.update(f) for f in loud(20)]
    assert "speech_start" not in events and "timeout" in events and len(calls) == 20


def test_silero_is_asked_about_each_frame_with_context(monkeypatch):
    import sys, types
    seen = []
    vad = types.ModuleType("faster_whisper.vad")
    vad.VadOptions = lambda **kw: kw
    vad.get_speech_timestamps = lambda audio, opts: seen.append((len(audio), opts)) or [{"start": 0, "end": len(audio)}]
    monkeypatch.setitem(sys.modules, "faster_whisper", types.ModuleType("faster_whisper"))
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)
    from jarvis.voice.endpointer import SileroSpeech
    s = SileroSpeech()
    assert all(s(f) for f in loud(10))
    assert [n for n, _ in seen] == [1280 * min(i, 8) for i in range(1, 11)]   # up to 0.64 s of context
    assert seen[0][1]["threshold"] == 0.5
