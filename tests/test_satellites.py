"""Room units (ESPHome voice satellites), with a fake board standing in for aioesphomeapi."""

import asyncio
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


def talk(seconds, level):
    return (np.full(int(16_000 * seconds), level, dtype=np.int16)).tobytes()


def run_turn(tmp_path, said, replies, audio):
    j, client = make(tmp_path, replies)
    j.settings.satellites, j.settings.port = "office@192.168.1.50", 8000
    j.settings.satellite_audio_base = "http://192.168.1.10:8000"
    sats = Satellites(j, FakeHub(said))
    unit = sats.units[0]
    board = FakeBoard()
    unit.client = board

    async def go():
        port = await unit.on_start("conv-1", 0, None, "Hey Jarvis")
        assert port == 0                                  # audio comes over the API
        for chunk in audio:
            await unit.on_audio(chunk)
        await unit._run
        body = b""
        sid = next(d["url"] for e, d in board.events if e == "TTS_END").rsplit("/", 1)[1][:-4]
        async for part in sats.streams.body(sats.streams.get(sid)):
            body += part
        return body

    body = asyncio.run(go())
    return j, client, board, body


def test_names_and_addresses():
    assert parse_satellites("office@192.168.1.50, Bedroom@10.0.0.7,junk") == [
        ("office", "192.168.1.50"), ("bedroom", "10.0.0.7")]


def test_a_question_to_the_office_unit(tmp_path):
    audio = [talk(0.3, 0), talk(1.5, 3000), talk(1.2, 0)]   # "what time is it" then quiet
    j, client, board, body = run_turn(tmp_path, "what's on my shopping list?", ["Milk and eggs, sir."], audio)
    names = [e for e, _ in board.events]
    assert names == ["RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "STT_END", "INTENT_START",
                     "INTENT_END", "TTS_START", "TTS_END", "RUN_END"]
    data = dict(board.events)
    assert data["STT_END"] == {"text": "what's on my shopping list?"}
    assert data["INTENT_END"] == {"conversation_id": "conv-1", "continue_conversation": "0"}
    assert data["TTS_START"] == {"text": "Milk and eggs, sir."}
    assert data["TTS_END"]["url"].startswith("http://192.168.1.10:8000/satellite/audio/")
    # The WAV he plays: a header for a stream, then his voice.
    assert body[:4] == b"RIFF" and struct.unpack("<I", body[24:28])[0] == 24_000 and len(body) >= 44 + 4000
    # The conversation is the office's own, in history like any room.
    assert [m["content"] for m in j.memory.recent_messages("room:office", 5)][-1] == "Milk and eggs, sir."


def test_a_question_back_keeps_the_unit_listening(tmp_path):
    audio = [talk(1.5, 3000), talk(1.2, 0)]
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
    assert a == b == wav_header(24_000) + np.ones(20, dtype=np.int16).tobytes()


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
    assert r.status_code == 200 and r.content == wav_header(24_000) + np.ones(10, dtype=np.int16).tobytes()
    assert c.get("/satellite/audio/made-up.wav").status_code == 404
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
        raise AssertionError("not needed when the voice settings list the wake words")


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
