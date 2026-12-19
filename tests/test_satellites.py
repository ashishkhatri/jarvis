"""Room units (ESPHome voice satellites), with a fake board standing in for aioesphomeapi."""

import asyncio
import time
import struct

import numpy as np

from jarvis.satellites import FRAME, AudioStreams, Satellite, Satellites, parse_satellites, wav_header
from test_core import make


class FakeSTT:
    def __init__(self, text):
        self.text, self.heard = text, []

    def transcribe(self, audio):
        self.heard.append(len(audio))
        return self.text


class FakeTTS:
    sample_rate = 24_000

    def synthesize(self, text):
        return np.full(2400, 1000, dtype=np.int16), 24_000   # 0.1 s per sentence


class FakeHub:
    def __init__(self, text):
        self.stt, self.tts = FakeSTT(text), FakeTTS()

    async def speech(self):
        return self.stt, self.tts


class FakeBoard:
    """What the board's side of the API looks like to Jarvis."""

    def __init__(self):
        self.events = []

    def send_voice_assistant_event(self, event, data):
        self.events.append((event, data))

    def media_player_command(self, key, **kw):
        self.events.append(("PLAY", {"key": key, **kw}))


def talk(seconds, level):
    return (np.full(int(16_000 * seconds), level, dtype=np.int16)).tobytes()


def run_turn(tmp_path, said, replies, audio, player_key=None):
    j, client = make(tmp_path, replies)
    j.settings.satellites, j.settings.port = "office@192.168.1.50", 8000
    j.settings.satellite_audio_base = "http://192.168.1.10:8000"
    sats = Satellites(j, FakeHub(said))
    sats.WAKE_SOUND_URL = "http://127.0.0.1:9/nothing.flac"   # tests never download (chime instead)
    unit = sats.units[0]
    board = FakeBoard()
    unit.client = board
    unit.player_key = player_key

    async def go():
        port = await unit.on_start("conv-1", 0, None, "Hey Jarvis")
        assert port == 0                                  # audio comes over the API
        for chunk in audio:
            await unit.on_audio(chunk)
        await unit._run
        await asyncio.sleep(0.3)                          # the end sound plays in the background
        body = b""
        if not any(e == "TTS_END" for e, _ in board.events):
            return body                                   # nothing said back
        sid = next(d["url"] for e, d in board.events if e == "TTS_END").rsplit("/", 1)[1].split(".")[0]
        async for part in sats.streams.body(sats.streams.get(sid)):
            body += part
        return body

    body = asyncio.run(go())
    return j, client, board, body


def test_names_and_addresses():
    assert parse_satellites("office@192.168.1.50, Bedroom@10.0.0.7,junk") == [
        ("office", "192.168.1.50"), ("bedroom", "10.0.0.7")]


def test_a_question_to_the_office_unit(tmp_path):
    audio = [talk(0.3, 0), talk(1.5, 3000), talk(2.0, 0)]   # "what time is it" then quiet
    j, client, board, body = run_turn(tmp_path, "what's on my shopping list?", ["Milk and eggs, sir."], audio)
    names = [e for e, _ in board.events]
    assert names == ["RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "STT_END", "INTENT_START",
                     "INTENT_END", "TTS_START", "TTS_END", "RUN_END"]
    data = dict(board.events)
    assert data["STT_END"] == {"text": "what's on my shopping list?"}
    assert data["INTENT_END"] == {"conversation_id": "conv-1", "continue_conversation": "1"}   # it keeps listening
    assert data["TTS_START"] == {"text": "Milk and eggs, sir."}
    assert data["TTS_END"]["url"].startswith("http://192.168.1.10:8000/satellite/audio/")
    # The WAV he plays: a header for a stream, then his voice.
    assert body[:4] == b"RIFF" and struct.unpack("<I", body[24:28])[0] == 24_000 and len(body) >= 44 + 4000
    # The conversation is the office's own, in history like any room.
    assert [m["content"] for m in j.memory.recent_messages("room:office", 5)][-1] == "Milk and eggs, sir."


def test_a_question_back_keeps_the_unit_listening(tmp_path):
    audio = [talk(1.5, 3000), talk(2.0, 0)]
    *_, board, _ = run_turn(tmp_path, "set a timer", ["For how long, sir?"], audio)
    assert dict(board.events)["INTENT_END"]["continue_conversation"] == "1"


def test_nothing_said_after_the_wake_word(tmp_path):
    audio = [talk(7, 0)]
    j, client = make(tmp_path, [])
    sats = Satellites(j, FakeHub(""))
    j.settings.satellites = "office@192.168.1.50"
    sats = Satellites(j, FakeHub(""))
    unit, board = sats.units[0], FakeBoard()
    unit.client = board

    async def go():
        await unit.on_start("c", 0, None, None)
        for chunk in audio:
            await unit.on_audio(chunk)
        await unit._run
    asyncio.run(go())
    assert [e for e, _ in board.events] == ["RUN_START", "STT_START", "ERROR", "RUN_END"]
    assert client.requests == []


def test_a_stream_can_be_read_more_than_once_while_its_made():
    streams = AudioStreams()

    async def go():
        sid, stream = streams.open()

        async def read():
            return b"".join([part async for part in streams.body(streams.get(sid))])
        first = asyncio.create_task(read())
        await asyncio.sleep(0)
        stream.put(np.ones(10, dtype=np.int16), 24_000)
        stream.put(np.ones(10, dtype=np.int16), 24_000)
        stream.close()
        return await first, await read()
    a, b = asyncio.run(go())
    assert a == b == wav_header(24_000) + (np.ones(20, dtype=np.int16) * 4).tobytes()   # levelled up (4x at most)


def test_the_board_fetches_his_voice_without_signing_in(tmp_path):
    from asgi_client import Client
    from jarvis.web import create_web_app
    j, _ = make(tmp_path, [])
    j.settings.web_password = "pw"
    sats = Satellites(j, FakeHub(""))
    sid, stream = sats.streams.open()
    stream.put(np.ones(10, dtype=np.int16), 24_000)
    stream.close()
    c = Client(create_web_app(j, satellites=sats))
    r = c.get(f"/satellite/audio/{sid}.wav")
    assert r.status_code == 200 and r.content == wav_header(24_000) + (np.ones(10, dtype=np.int16) * 4).tobytes()
    assert c.get("/satellite/audio/made-up.wav").status_code == 404
    r = c.get(f"/satellite/audio/{sid}.flac")                # what a Home Assistant-style unit takes
    assert r.status_code == 200 and r.headers["content-type"] == "audio/flac" and r.content[:4] == b"fLaC"
    assert c.get(f"/satellite/audio/{sid}.mp3").status_code == 404
    assert c.get("/api/agenda").status_code == 401          # everything else still needs signing in


class _Word:
    def __init__(self, id, wake_word):
        self.id, self.wake_word = id, wake_word


class _Config:
    def __init__(self, active):
        self.available_wake_words = [_Word("okay_nabu", "Okay Nabu"), _Word("hey_jarvis", "Hey Jarvis"),
                                     _Word("hey_mycroft", "Hey Mycroft")]
        self.active_wake_words = active


class _VoiceClient:
    def __init__(self, active):
        self.config, self.set = _Config(active), []

    async def get_voice_assistant_configuration(self, timeout):
        return self.config

    async def set_voice_assistant_configuration(self, active):   # a coroutine, as in aioesphomeapi
        self.set.append(active)
        self.config.active_wake_words = active

    async def list_entities_services(self):
        return [], []


def test_room_unit_is_told_to_listen_for_hey_jarvis():
    unit = Satellite(None, "office", "192.168.1.43", "")
    client = _VoiceClient(["okay_nabu"])
    asyncio.run(unit._prefer_hey_jarvis(client))
    assert client.set == [["hey_jarvis"]]
    client = _VoiceClient(["hey_jarvis"])            # already right: left alone
    asyncio.run(unit._prefer_hey_jarvis(client))
    assert client.set == []


def test_answer_header_goes_out_before_the_first_sentence_is_spoken():
    streams = AudioStreams()
    sid, stream = streams.open(24_000)

    async def first_bytes():
        body = streams.body(stream)
        return await asyncio.wait_for(body.__anext__(), 0.1)   # nothing spoken yet

    head = asyncio.run(first_bytes())
    assert head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    assert struct.unpack("<I", head[24:28])[0] == 24_000


def test_answer_as_flac_for_units_that_only_take_flac():
    from jarvis.flac import FlacStream, _crc16
    streams = AudioStreams()
    sid, stream = streams.open(24_000)
    pcm = (np.sin(np.arange(10_000) / 7) * 30000).astype(np.int16)   # already loud: sent unchanged

    async def all_bytes():
        out = b""
        body = streams.body(stream, "flac")
        out += await body.__anext__()                    # header straight away
        stream.put(pcm[:6000], 24_000)
        stream.put(pcm[6000:], 24_000)
        stream.close()
        async for chunk in body:
            out += chunk
        return out

    data = asyncio.run(all_bytes())
    assert data[:4] == b"fLaC" and int.from_bytes(data[18:21], "big") >> 4 == 24_000
    frames = data[42:].split(b"\xff\xf8\x70\x08")
    assert len(frames) == 4                             # 3 frames (4096 + 4096 + 1808 samples)
    # each frame carries its samples verbatim, big-endian, and a valid checksum
    first = b"\xff\xf8\x70\x08" + frames[1]
    assert _crc16(first[:-2]) == int.from_bytes(first[-2:], "big")
    body = first[4 + 1 + 2 + 1 + 1:-2]                  # frame no., block size, crc8, subframe byte
    assert np.array_equal(np.frombuffer(body, ">i2"), pcm[:4096])


class _Fmt:
    def __init__(self, fmt, rate, purpose):
        self.format, self.sample_rate, self.purpose = fmt, rate, purpose


class _Player:
    name = "Media Player"
    options = None

    def __init__(self, formats):
        self.supported_formats = formats


def test_unit_audio_format_is_read_from_its_media_player():
    unit = Satellite(None, "office", "192.168.1.43", "")
    unit._read_audio_formats([_Player([_Fmt("flac", 48000, "announcement")])])
    assert unit.audio_format == "flac"
    unit._read_audio_formats([_Player([_Fmt("wav", 16000, "announcement")])])
    assert unit.audio_format == "wav"


def test_answer_is_brought_up_to_near_full_volume_without_clipping():
    streams = AudioStreams()
    _, stream = streams.open(24_000)
    stream.put(np.array([0, 4000, -4000], dtype=np.int16), 24_000)     # quiet first sentence: 4x
    stream.put(np.array([0, 16000, -16000], dtype=np.int16), 24_000)   # louder later: gain lowered, no clipping
    first, second = (np.frombuffer(c, dtype=np.int16) for c in stream.chunks)
    assert list(first) == [0, 16000, -16000]
    assert abs(int(second[1]) - int(0.89 * 32767)) <= 1 and max(abs(second.astype(int))) < 32767


def test_never_mind_ends_the_conversation_without_an_answer(tmp_path):
    audio = [talk(1.0, 3000), talk(2.0, 0)]
    j, client, board, body = run_turn(tmp_path, "Never mind.", [], audio)
    names = [e for e, _ in board.events]
    assert names[-2:] == ["STT_END", "RUN_END"] and "TTS_END" not in names
    assert client.requests == []                          # the model wasn't asked


class BinarySensorInfo:
    def __init__(self, key, name):
        self.key, self.name = key, name


class LightInfo:
    def __init__(self, key, name, effects):
        self.key, self.name, self.effects = key, name, effects


class _State:
    def __init__(self, key, state):
        self.key, self.state = key, state


class _LightClient:
    def __init__(self):
        self.commands, self.on_state = [], None

    async def list_entities_services(self):
        return [BinarySensorInfo(7, "Speech detected"), LightInfo(9, "LED Ring", ["None", "Breathe", "Twinkle"])], []

    def subscribe_states(self, cb):
        self.on_state = cb

    def light_command(self, key, **kw):
        self.commands.append((key, kw))

    async def get_voice_assistant_configuration(self, timeout):
        return _Config(["hey_jarvis"])


def test_the_ring_glows_while_someone_talks():
    unit = Satellite(None, "office", "192.168.1.43", "")
    client = _LightClient()

    async def go():
        await unit._prefer_hey_jarvis(client)
        client.on_state(_State(7, True))
        lit = list(client.commands)
        client.on_state(_State(7, False))
        await asyncio.sleep(1.3)                               # off a moment after the talking stops
        return lit, client.commands

    lit, commands = asyncio.run(go())
    assert lit == [(9, {"state": True, "brightness": 0.3, "rgb": (0.0, 0.35, 1.0), "effect": "Breathe"})]
    assert commands[-1] == (9, {"state": False})


def test_the_ring_is_left_to_the_firmware_during_a_conversation():
    unit = Satellite(None, "office", "192.168.1.43", "")
    client = _LightClient()

    async def go():
        await unit._prefer_hey_jarvis(client)
        unit._run = asyncio.ensure_future(asyncio.sleep(5))   # in a conversation
        client.on_state(_State(7, True))
        unit._run.cancel()
        return client.commands

    assert asyncio.run(go()) == []


def test_no_chime_after_an_ordinary_answer(tmp_path):
    audio = [talk(1.5, 3000), talk(2.0, 0)]
    *_, board, _ = run_turn(tmp_path, "what's on my shopping list?", ["Milk, sir."], audio, player_key=5)
    assert "PLAY" not in [e for e, _ in board.events]


def test_a_falling_chime_when_you_say_stop(tmp_path):
    audio = [talk(1.0, 3000), talk(2.0, 0)]
    *_, board, _ = run_turn(tmp_path, "Stop.", [], audio, player_key=5)
    names = [e for e, _ in board.events]
    assert names[-2:] == ["RUN_END", "PLAY"]
    play = dict(board.events)["PLAY"]
    assert play["key"] == 5 and play["announcement"] is True and "/satellite/audio/" in play["media_url"]


def test_a_falling_chime_when_listening_times_out(tmp_path):
    audio = [talk(0.5, 0)]                                   # silence, then the board stops sending
    *_, board, _ = run_turn(tmp_path, "", [], audio, player_key=5)
    assert [e for e, _ in board.events][-2:] == ["RUN_END", "PLAY"]


def test_the_end_sound_is_the_wake_sound_backwards():
    from jarvis.satellites import reversed_sound
    rate = 24_000
    rising = np.concatenate([np.zeros(240, np.int16),
                             (np.sin(np.arange(2400) / 5) * np.linspace(1000, 20000, 2400)).astype(np.int16),
                             np.zeros(4800, np.int16)])                  # quiet start, loud end, silent tail
    out = reversed_sound(rising, rate)
    assert len(out) < len(rising)                                         # the silent tail is gone
    assert abs(int(out[len(out) // 8])) > abs(int(out[-len(out) // 8]))  # now loud first, quiet last
    assert out[0] == 0 and abs(int(out[-1])) < 300                        # faded in and out: no clicks


def test_the_end_sound_falls_back_to_a_chime(tmp_path):
    j, _ = make(tmp_path, [])
    sats = Satellites(j, FakeHub(""))
    sats.WAKE_SOUND_URL = "http://127.0.0.1:9/nothing.flac"             # unreachable
    pcm = asyncio.run(sats._end_sound(24_000))
    from jarvis.voice.engines import chime
    assert np.array_equal(pcm, chime(24_000, closing=True))


class SelectInfo:
    def __init__(self, key, name, options):
        self.key, self.name, self.options = key, name, options


class _SelectClient(_LightClient):
    async def list_entities_services(self):
        return [SelectInfo(4, "Wake word sensitivity", ["Slightly sensitive", "Moderately sensitive", "Very sensitive"])], []

    def select_command(self, key, option):
        self.commands.append((key, option))


def test_wake_word_sensitivity_is_set_from_the_settings(tmp_path):
    j, _ = make(tmp_path, [])
    j.settings.satellite_wake_sensitivity = "moderately"
    sats = Satellites(j, FakeHub(""))
    unit = Satellite(sats, "office", "192.168.1.43", "")
    client = _SelectClient()

    async def go():
        await unit._prefer_hey_jarvis(client)
        client.on_state(_State(4, "Slightly sensitive"))
        return client.commands

    assert asyncio.run(go()) == [(4, "Moderately sensitive")]


def test_hey_jarvis_while_he_talks_starts_a_new_conversation(tmp_path):
    # The unit ends the old run and starts a new one; its "stop" for the old run can arrive after
    # the new start. That stop mustn't end the new conversation.
    j, client = make(tmp_path, ["Milk and eggs, sir."])
    j.settings.satellites, j.settings.port = "office@192.168.1.50", 8000
    j.settings.satellite_audio_base = "http://192.168.1.10:8000"
    sats = Satellites(j, FakeHub("what's on my shopping list?"))
    sats.WAKE_SOUND_URL = "http://127.0.0.1:9/nothing.flac"
    unit = sats.units[0]
    board = FakeBoard()
    unit.client = board

    async def go():
        await unit.on_start("conv-1", 0, None, "Hey Jarvis")      # the first conversation
        await unit.on_audio(talk(0.2, 3000))
        await unit.on_start("conv-2", 0, None, "Hey Jarvis")      # interrupted...
        await unit.on_stop()                                       # ...and the old run's stop arrives late
        for chunk in [talk(1.5, 3000), talk(2.0, 0)]:
            await unit.on_audio(chunk)
        await unit._run

    asyncio.run(go())
    data = dict(board.events)
    assert data["STT_END"] == {"text": "what's on my shopping list?"}
    assert data["TTS_START"] == {"text": "Milk and eggs, sir."}


def test_the_end_sound_is_the_wake_sounds_instrument_playing_our_notes():
    from jarvis.satellites import last_note, notes_on, pitch_of
    rate = 24_000

    def bell(freq, seconds=0.3):
        t = np.arange(int(rate * seconds)) / rate
        return np.sin(2 * np.pi * freq * t) * np.exp(-t * 12) * 12000

    # a wake sound: two bell notes, 660 Hz then 990 Hz, 0.12 s apart
    wake = np.zeros(int(rate * 0.5))
    wake[:len(bell(660))] += bell(660)
    wake[int(rate * 0.12):int(rate * 0.12) + len(bell(990))] += bell(990)
    wake = wake.astype(np.int16)
    assert abs(pitch_of(last_note(wake, rate)[:int(rate * 0.1)], rate) - 990) < 30   # found its last note
    out = notes_on(wake, rate)
    first, second = out[:int(rate * 0.05)], out[int(rate * 0.3):int(rate * 0.35)]   # each note on its own
    assert abs(pitch_of(first.astype(np.float32), rate) - 1320) < 40   # our notes: 1320 Hz...
    assert abs(pitch_of(second.astype(np.float32), rate) - 880) < 40   # ...then 880 Hz
    assert np.max(np.abs(out)) <= np.max(np.abs(wake)) + 1             # no louder than the wake sound
    assert len(out) > rate * 0.3                                       # rings out, not clipped


class _ActionBoard(FakeBoard):
    def execute_service(self, service, data):
        self.events.append(("ACTION", {"name": service.name, "data": data}))


class UserService:
    def __init__(self, name):
        self.name, self.key, self.args = name, 1, []


def test_hey_jarvis_during_an_answer_starts_listening_again(tmp_path):
    # This firmware turns "Hey Jarvis" during an answer into just "stop" (its log: "Wake word
    # ignored: stopping the running voice assistant"). Jarvis starts it listening with start_va.
    j, _ = make(tmp_path, [])
    j.settings.satellites = "office@192.168.1.50"
    sats = Satellites(j, FakeHub(""))
    unit = sats.units[0]
    unit.client = _ActionBoard()
    unit.services = {"start_va": UserService("start_va"), "stop_va": UserService("stop_va")}
    asyncio.run(sats.listen_again(unit))
    assert unit.client.events == [("ACTION", {"name": "start_va", "data": {}})]


def test_the_unit_log_line_triggers_listening_again(tmp_path):
    j, _ = make(tmp_path, [])
    sats = Satellites(j, FakeHub(""))
    unit = Satellite(sats, "office", "192.168.1.43", "")
    called = []

    async def listen_again(u):
        called.append(u)
    sats.listen_again = listen_again

    class LogClient:
        def subscribe_logs(self, on_log, log_level=None, dump_config=None):
            self.on_log = on_log

    client = LogClient()

    async def go():
        await unit._follow_unit_log(client)
        msg = type("M", (), {"message": b"[I][main:1724]: Wake word ignored: stopping the running voice assistant"})()
        client.on_log(msg)
        await asyncio.sleep(0)

    asyncio.run(go())
    assert called == [unit]


def test_the_unit_can_be_told_to_stop_after_each_answer(tmp_path):
    audio = [talk(1.5, 3000), talk(2.0, 0)]
    j, client = make(tmp_path, ["Milk, sir."])
    j.settings.satellite_follow_up = False
    j.settings.satellites, j.settings.port = "office@192.168.1.50", 8000
    j.settings.satellite_audio_base = "http://192.168.1.10:8000"
    sats = Satellites(j, FakeHub("what's on my shopping list?"))
    sats.WAKE_SOUND_URL = "http://127.0.0.1:9/nothing.flac"
    unit = sats.units[0]
    unit.client = board = FakeBoard()

    async def go():
        await unit.on_start("conv-1", 0, None, "Hey Jarvis")
        for chunk in audio:
            await unit.on_audio(chunk)
        await unit._run

    asyncio.run(go())
    assert dict(board.events)["INTENT_END"]["continue_conversation"] == "0"


class BlipHub(FakeHub):
    """Speech-to-text that hears nothing in a short blip, and the question in the longer recording."""
    def __init__(self):
        super().__init__("")

    async def speech(self):
        stt, tts = await super().speech()

        class STT:
            def transcribe(self, pcm):
                return "" if len(pcm) < 16_000 * 1.5 else "what's on my shopping list?"
        return STT(), tts


def test_a_blip_that_comes_out_as_nothing_keeps_it_listening(tmp_path):
    j, client = make(tmp_path, ["Milk, sir."])
    j.settings.satellites = "office@192.168.1.50"
    j.settings.satellite_audio_base = "http://192.168.1.10:8000"
    sats = Satellites(j, BlipHub())
    sats.WAKE_SOUND_URL = "http://127.0.0.1:9/nothing.flac"
    unit = sats.units[0]
    unit.client = board = FakeBoard()

    async def go():
        await unit.on_start("conv-1", 0, None, "")
        # a blip (his voice's tail), quiet long enough to end it, then the real question
        for chunk in [talk(0.3, 3000), talk(2.0, 0), talk(1.8, 3000), talk(2.0, 0)]:
            await unit.on_audio(chunk)
        await unit._run

    asyncio.run(go())
    data = dict(board.events)
    assert data["STT_END"] == {"text": "what's on my shopping list?"}
    assert "PLAY" not in data                                   # no end sound: it didn't give up


def test_a_one_second_pause_doesnt_end_your_turn(tmp_path):
    j, _ = make(tmp_path, [])
    ep = Satellites(j, FakeHub(""))._endpointer()                        # SPEECH_PAUSE, 1.6 s
    frames = [np.full(1280, 3000, np.int16)] * 12 + [np.zeros(1280, np.int16)] * 13   # ~1 s talk, ~1 s pause
    assert "end" not in [ep.update(f) for f in frames]


class _RouteClient(_LightClient):
    async def list_entities_services(self):
        return [SelectInfo(6, "DSP route", ["ASR to STT and wake word", "Comms to STT, ASR to wake word",
                                            "ASR to wake word"])], []

    def select_command(self, key, option):
        self.commands.append((key, option))


def test_dsp_route_is_set_from_the_settings(tmp_path):
    j, _ = make(tmp_path, [])
    j.settings.satellite_dsp_route = "asr to stt"
    sats = Satellites(j, FakeHub(""))
    unit = Satellite(sats, "office", "192.168.1.43", "")
    client = _RouteClient()

    async def go():
        await unit._prefer_hey_jarvis(client)
        client.on_state(_State(6, "Comms to STT, ASR to wake word"))
        return client.commands

    assert asyncio.run(go()) == [(6, "ASR to STT and wake word")]


def _frames(seconds, amp):
    n = round(seconds / 0.08)
    rng = np.random.default_rng(int(amp) + n)
    return [(rng.normal(0, amp, 1280)).clip(-32768, 32767).astype(np.int16) for _ in range(n)]


def test_a_tv_across_the_room_doesnt_keep_the_turn_going(tmp_path):
    j, _ = make(tmp_path, [])
    ep = Satellites(j, FakeHub(""))._endpointer()
    ep.reset(no_speech_timeout=6.0)
    you, tv = _frames(2.0, 4000), _frames(30.0, 600)       # the TV ~16 dB quieter, never pausing
    events = [ep.update(f) for f in you + tv]
    assert "end" in events
    ended_at = events.index("end") * 0.08
    assert ended_at < 2.0 + 2.0                              # ends ~1.6 s after you stop, not at 60 s
    assert ep.voice_db is not None and ep.background_db < ep.voice_db - 10


def test_without_voice_gating_the_tv_keeps_it_going(tmp_path):
    j, _ = make(tmp_path, [])
    j.settings.satellite_voice_margin = 0                    # off
    ep = Satellites(j, FakeHub(""))._endpointer()
    ep.reset(no_speech_timeout=6.0)
    events = [ep.update(f) for f in _frames(2.0, 4000) + _frames(10.0, 600)]
    assert "end" not in events                               # what happened before


def test_the_tv_cant_start_a_follow_up(tmp_path):
    j, _ = make(tmp_path, [])
    sats = Satellites(j, FakeHub(""))
    unit = sats.units[0] if sats.units else Satellite(sats, "office", "192.168.1.43", "")
    unit.voice_db, unit.woken_by_word = -20.0, False         # you spoke at ~-20 dB last turn
    ep = sats._endpointer(unit)
    ep.reset(no_speech_timeout=3.0)
    events = [ep.update(f) for f in _frames(4.0, 600)]       # only the TV
    assert "speech_start" not in events and events[-1] == "timeout"


def test_a_tv_that_goes_up_and_down_still_counts_as_background(tmp_path):
    # Your voice ~-18 dB; the TV mostly ~-40 dB, but with louder moments up to ~-29 dB, above a
    # fixed 14 dB margin under your voice. It mustn't keep the turn going.
    j, _ = make(tmp_path, [])
    ep = Satellites(j, FakeHub(""))._endpointer()
    ep.reset(no_speech_timeout=6.0)
    rng = np.random.default_rng(7)
    tv = []
    for i in range(round(30 / 0.08)):
        amp = 1100 if rng.random() < 0.25 else 300           # a quarter of the frames are loud moments
        tv.append(rng.normal(0, amp, 1280).astype(np.int16))
    events = [ep.update(f) for f in _frames(2.0, 4000) + tv]
    assert "end" in events and events.index("end") * 0.08 < 2.0 + 4.0


def test_you_still_count_when_you_pause_mid_sentence(tmp_path):
    j, _ = make(tmp_path, [])
    ep = Satellites(j, FakeHub(""))._endpointer()
    ep.reset(no_speech_timeout=6.0)
    tv = lambda s: _frames(s, 300)                          # noqa: E731
    events = [ep.update(f) for f in _frames(2.0, 4000) + tv(1.0) + _frames(2.0, 3000) + tv(1.0)]
    assert "end" not in events                               # a 1 s pause with the TV on doesn't end it


class _EventClient(_LightClient):
    def subscribe_service_calls(self, cb):
        self.on_call = cb


def test_saying_stop_while_he_talks_plays_the_end_sound(tmp_path):
    j, _ = make(tmp_path, [])
    sats = Satellites(j, FakeHub(""))
    unit = Satellite(sats, "office", "192.168.1.43", "")
    played = []
    sats._session_over_sound = lambda u: played.append(u)
    client = _EventClient()

    async def go():
        await unit._prefer_hey_jarvis(client)
        call = type("Call", (), {"service": "esphome.wake_word_detected", "data": {"wake_word": "Stop"}})()
        client.on_call(call)
        await asyncio.sleep(0.5)

    asyncio.run(go())
    assert played == [unit]


def test_a_dismissal_is_in_the_chat_with_what_became_of_it(tmp_path):
    audio = [talk(1.0, 3000), talk(2.0, 0)]
    j, client, board, body = run_turn(tmp_path, "Stop.", [], audio)
    rows = j.memory._query("SELECT role, content FROM messages ORDER BY id")
    assert [(r["role"], r["content"]) for r in rows][-2:] == [("user", "Stop."), ("tool", "[heard] Ended the conversation")]


def test_made_up_text_is_in_the_chat_marked_as_ignored(tmp_path):
    audio = [talk(1.5, 3000), talk(2.0, 0)]
    j, client, board, body = run_turn(tmp_path, "Thank you for watching.", [], audio)
    rows = [(r["role"], r["content"]) for r in j.memory._query("SELECT role, content FROM messages ORDER BY id")]
    assert ("user", "Thank you for watching.") in rows
    assert any(c.startswith("[heard] Ignored: made up from background noise") for _, c in rows)


def test_after_stop_it_doesnt_listen_for_a_reply(tmp_path):
    j, _ = make(tmp_path, [])
    j.settings.satellites = "office@192.168.1.50"
    sats = Satellites(j, FakeHub(""))
    sats._session_over_sound = lambda u: None
    unit = sats.units[0]
    unit.client = board = FakeBoard()
    client = _EventClient()

    async def go():
        await unit._prefer_hey_jarvis(client)
        call = type("Call", (), {"service": "esphome.wake_word_detected", "data": {"wake_word": "Stop"}})()
        client.on_call(call)
        await asyncio.sleep(0.5)
        await unit.on_start("conv-1", 0, None, "")             # the unit going on to listen for a reply
        return unit._run

    run = asyncio.run(go())
    assert run is None and board.events[-1] == ("RUN_END", {})  # closed straight away, no conversation
    assert j.memory._query("SELECT content FROM messages WHERE role='user'")[0]["content"] == "Stop."


def test_hey_jarvis_right_after_stop_still_works(tmp_path):
    j, _ = make(tmp_path, [])
    j.settings.satellites = "office@192.168.1.50"
    sats = Satellites(j, FakeHub(""))
    unit = sats.units[0]
    unit.client = FakeBoard()
    unit._stopped_at = time.monotonic()

    async def go():
        await unit.on_start("conv-2", 0, None, "Hey Jarvis")     # you, on purpose
        started = unit._run is not None
        unit._run.cancel()
        return started

    assert asyncio.run(go())
