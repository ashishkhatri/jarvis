"""Command line: `jarvis chat`, `jarvis serve`, `jarvis check`, and memory/approval helpers."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

log = logging.getLogger(__name__)


def _chat(args) -> None:
    from .app import build

    j = build()
    print(f"Jarvis ({j.settings.llm_model} at {j.settings.llm_base_url}). Ctrl+C or 'quit' to exit.")
    channel = "voice" if args.voice else "text"

    from .scheduler import Scheduler

    async def show(text: str) -> None:
        print(f"\njarvis> {text}\nyou> ", end="", flush=True)

    async def loop() -> None:
        asyncio.create_task(Scheduler(j, announce=show, session=args.session).run())
        while True:
            try:
                text = await asyncio.to_thread(input, "you> ")
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if text.strip().lower() in {"quit", "exit"}:
                return
            try:
                async def notify(msg: str) -> None:
                    print(f"jarvis> {msg}")

                reply = await j.brain.respond(text, session=args.session, channel=channel, notify=notify)
            except Exception as exc:
                print(f"[error talking to the model: {exc}]")
                continue
            print(f"jarvis> {reply}")

    asyncio.run(loop())


def _serve(args) -> None:
    """Run Jarvis as a server: the web app (with hands-free browser rooms), reminders and push."""
    from .app import build
    from .notify import make_notifier
    from .rooms import RoomHub
    from .scheduler import Scheduler
    from .web import serve_web

    j = build()
    if args.host:
        j.settings.host = args.host
    if args.port:
        j.settings.port = args.port
    hub = RoomHub(j)
    from .satellites import Satellites

    satellites = Satellites(j, hub)   # room units (SATELLITES in .env)
    notifier = make_notifier(j.settings)
    if notifier:
        j.gate.notifier = notifier.approval
        if j.settings.ntfy_voice:
            from .clips import Clips

            notifier.voice = hub.voice_clip
            notifier.clips = Clips(j.settings.data_dir / "clips")

    async def announce(text: str) -> None:
        spoken = await hub.announce(text)  # aloud in any open hands-free tab
        units = await satellites.announce(text)  # and every room unit
        log.info("announcement (%d hands-free tab(s), %d room unit(s)): %s", spoken, units, text)
        if notifier:
            await notifier.announcement(text)  # and to the phone

    async def main() -> None:
        from . import watchdog

        watchdog.start()  # logs what's running if the main loop ever gets stuck
        satellites.start()
        scheduler = Scheduler(j, announce=announce, session="room:web")
        if notifier:
            scheduler.push = lambda text: notifier.push(text, title="Jarvis", tags=["moneybag"])
            maps = getattr(j.brain, "maps", None)
            if maps is not None:
                maps.push = lambda text, link: notifier.push(text, title="Directions", tags=["round_pushpin"], click=link)
        doorbell = getattr(j.brain, "doorbell", None)
        if doorbell is not None and doorbell.enabled:
            async def say_in_rooms(text: str) -> None:   # the phone gets the picture instead
                j.memory.log("room:web", "assistant", text)
                await hub.announce(text)
                await satellites.announce(text)

            doorbell.say = say_in_rooms
            doorbell.quiet = scheduler.quiet
            if notifier:
                doorbell.push_image = lambda text, jpeg: notifier.spoken_picture(text, jpeg, title="Front door",
                                                                             tags=["door"])
            doorbell.start()
        await asyncio.gather(scheduler.run(),
                             serve_web(j, hub=hub, satellites=satellites))

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped.")


async def _context_length(j) -> str:
    """Ask LM Studio how much context the loaded model has (LM Studio-specific endpoint)."""
    import json as _json
    import urllib.request

    base = j.settings.llm_base_url.rstrip("/")
    root = base[:-3] if base.endswith("/v1") else base
    url = f"{root}/api/v0/models/{j.settings.llm_model}"
    try:
        data = await asyncio.to_thread(lambda: _json.loads(urllib.request.urlopen(url, timeout=10).read()))
    except Exception as exc:
        return f"unknown ({exc})"
    loaded = data.get("loaded_context_length")
    maxc = data.get("max_context_length")
    if loaded and loaded < 16384:
        return (f"{loaded} tokens -- TOO SMALL. In LM Studio set this model's Context Length to 32768 "
                f"and reload it (max {maxc}).")
    return f"{loaded or '?'} tokens loaded (max {maxc})"


def _check(args) -> None:
    """Prove the model link works, set up thinking control, and test tool calling."""
    import time

    from .app import build
    from .thinking import probe, save_profile

    j = build()

    async def run() -> int:
        from .meetings import apps_using_mic

        using = apps_using_mic()
        print("0. Apps using the microphone right now:", ", ".join(using) if using else "none")
        if using:
            print("   Jarvis stays quiet while these hold the mic. If one always does, add it to "
                  "MIC_PAUSE_IGNORE in .env.")
        print(f"1. Listing models at {j.settings.llm_base_url} ...")
        try:
            models = await j.brain.client.models.list()
        except Exception as exc:
            print(f"   FAILED: {exc}\n   Is LM Studio's server on and reachable?")
            return 1
        ids = [m.id for m in models.data]
        print(f"   OK: {ids}")
        if j.settings.llm_model not in ids:
            print(f"   WARNING: LLM_MODEL={j.settings.llm_model!r} is not in that list. Copy the exact id into .env.")
            return 1

        print("   Context length:", await _context_length(j))
        print(f"2. Finding how to switch thinking off per request for {j.settings.llm_model} ...")
        profile = await probe(j.brain.client, j.settings)
        save_profile(j.settings, profile)
        j.brain.profile = profile
        print(f"   Saved: method = {profile['method']}")

        print("3. A question that needs a tool (should use get_agenda) ...")
        start = time.monotonic()
        reply = await j.brain.respond("What's on my calendar ten days from now?", session="selftest")
        secs = time.monotonic() - start
        used = bool(j.brain._turn["tools"])
        print(f"   Reply in {secs:.1f} s: {reply}")
        print("   OK: tool calling works." if used else "   WARNING: the model answered without using the tool.")

        print("4. A normal conversational turn (thinking off) ...")
        start = time.monotonic()
        reply = await j.brain.respond("How are you today?", session="selftest")
        print(f"   Reply in {time.monotonic() - start:.1f} s: {reply}")

        model = j.settings.embed_model
        print(f"5. Searching notes by meaning (EMBED_MODEL={model or 'not set'}) ...")
        if not model:
            print("   Off: notes are found by keywords only. See EMBED_MODEL in .env.example.")
        else:
            start = time.monotonic()
            vec = await j.brain.notebook._embed(["where is the passport"], "query")
            if vec:
                print(f"   OK: {len(vec[0])}-number vectors in {time.monotonic() - start:.1f} s.")
            else:
                print(f"   FAILED: is {model!r} loaded in LM Studio, with that exact id?")

        home = j.brain.home
        print("6. Home Assistant ...")
        if not home.enabled:
            print("   Not set up (HA_URL and HA_TOKEN in .env).")
        else:
            try:
                devices = await home.devices()
                rooms = {d["area"] for d in devices if d["area"]}
                print(f"   OK: {len(devices)} devices in {len(rooms)} rooms" +
                      ("" if rooms else " (assign devices to areas in Home Assistant so rooms work)"))
            except Exception as exc:
                print(f"   FAILED: {exc}")

        mon = j.brain.monitor
        print("7. Server monitoring ...")
        if not mon.enabled:
            print("   Not set up (PVE_URL and PVE_TOKEN in .env).")
        else:
            snap = await mon.snapshot()
            if snap.get("error"):
                print(f"   FAILED: {snap['error']}")
            else:
                n = snap["nodes"]
                print(f"   OK: {len(n)} node(s), {sum(len(x['guests']) for x in n)} containers/VMs, "
                      f"{sum(len(x['pools']) for x in n)} ZFS pool(s)")
            for svc in snap["services"]:
                print(f"   {svc['name']}: {'up' if svc['up'] else 'DOWN'} ({svc['detail']})")
        return 0

    sys.exit(asyncio.run(run()))


def _bench(args) -> None:
    """Measure where a request's time goes: reading the prompt, writing the reply, hearing, speaking."""
    import json as _json
    import time

    from .app import build

    j = build()
    brain, settings = j.brain, j.settings

    async def ask(messages, tools, label):
        kwargs = {"extra_body": {**settings.llm_extra_body, **brain.profile.get("think_off", {})} or None}
        if tools:
            kwargs["tools"] = tools
        start = time.monotonic()
        first = None
        usage = None
        pieces = 0
        stream = await brain.client.chat.completions.create(
            model=settings.llm_model, messages=messages, temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens, stream=True, stream_options={"include_usage": True}, **kwargs)
        async for chunk in stream:
            if chunk.usage:
                usage = chunk.usage
            if chunk.choices:
                d = chunk.choices[0].delta
                if (getattr(d, "content", None) or getattr(d, "tool_calls", None)
                        or getattr(d, "reasoning_content", None)):
                    pieces += 1
                    if first is None:
                        first = time.monotonic() - start
        total = time.monotonic() - start
        first = first if first is not None else total
        out_tokens = getattr(usage, "completion_tokens", None) or pieces
        prompt_tokens = getattr(usage, "prompt_tokens", None)
        writing = max(total - first, 0.001)
        print(f"   {label:<34} reading prompt {first:5.1f} s | writing {writing:4.1f} s "
              f"({out_tokens} tokens, {out_tokens / writing:4.0f}/s) | prompt {prompt_tokens or '?'} tokens")
        return first, total

    async def run() -> int:
        tools = brain.registry.schemas()
        tool_chars = len(_json.dumps(tools))
        msgs = brain.build_messages("What's on my calendar tomorrow?", "bench", "voice")
        system_chars = len(msgs[0]["content"])
        print(f"Model: {settings.llm_model} at {settings.llm_base_url}")
        print(f"Prompt parts: instructions ~{system_chars // 4} tokens, {len(tools)} tools ~{tool_chars // 4} tokens, "
              f"live context ~{len(msgs[-1]['content']) // 4} tokens\n")
        print("1. The model (streams each request to separate reading the prompt from writing the reply)")
        try:
            a, _ = await ask(msgs, tools, "First request")
            b, _ = await ask(msgs, tools, "Same request again")
            c, _ = await ask(brain.build_messages("Is there anything on the shopping list?", "bench", "voice"),
                             tools, "Different question")
            d, _ = await ask(msgs, None, "Without any tools")
            # What really happens between your messages: the memory pass (a different, short prompt)
            # runs after every reply. Does that make LM Studio forget the long one?
            other = [{"role": "system", "content": "Reply with an empty JSON list."},
                     {"role": "user", "content": "User said: thanks\nJarvis replied: You're welcome."}]
            await ask(other, None, "A short unrelated request")
            e, _ = await ask(msgs, tools, "First request again, after that")
            # The next turn, as Jarvis builds it: the earlier question goes back into the history
            # without its <context> block, so the prompt stops matching the last one partway in.
            q1 = "What's on my calendar tomorrow?"
            a1 = "Nothing on the calendar tomorrow, sir."
            ctx2 = brain.build_messages("And on Friday?", "bench", "voice")[-1]
            now_way = msgs[:-1] + [{"role": "user", "content": q1}, {"role": "assistant", "content": a1}, ctx2]
            await ask(msgs, tools, "Turn 1 again (to start clean)")
            f, _ = await ask(now_way, tools, "Turn 2, as sent now")
            # The same, but the earlier question keeps its <context>: the prompt only grows.
            grown = msgs + [{"role": "assistant", "content": a1}, ctx2]
            await ask(msgs, tools, "Turn 1 again (to start clean)")
            g, _ = await ask(grown, tools, "Turn 2, earlier context kept")
            # What happens between your real messages: Jarvis's reply, then the memory pass (its own
            # ~1,900-token prompt), then a pause before you speak again.
            import random
            words = " ".join(f"note{random.randint(0, 10**9)}" for _ in range(900))
            memory_like = [{"role": "system", "content": "You keep notes. Reply with an empty JSON list.\n" + words},
                           {"role": "user", "content": "User said: thanks\nJarvis replied: You're welcome."}]
            await ask(msgs, tools, "Turn 1 again (to start clean)")
            await ask(memory_like, None, "A memory-pass-sized request")
            print("   (waiting 20 s, like a pause between your messages)")
            await asyncio.sleep(20)
            h, _ = await ask(now_way, tools, "Turn 2 after that")
            await ask(msgs, tools, "Turn 1 again (to start clean)")
            print("   (waiting 20 s, nothing in between)")
            await asyncio.sleep(20)
            k, _ = await ask(now_way, tools, "Turn 2 after just a pause")
        except Exception as exc:
            print(f"   FAILED: {exc}")
            return 1
        print()
        if max(a, b, c) < 1.5:
            print("   Reading the prompt is fast (under 1.5 s every time).")
        elif b < a * 0.5 and c < a * 0.5:
            print("   Reuse is working: repeat requests skip re-reading the instructions and tools.")
        else:
            print("   Repeat requests aren't getting faster, so LM Studio is re-reading the whole prompt each time.")
        if b < a * 0.5:
            if e > a * 0.7:
                print(f"   But one unrelated request in between (like the memory pass after every reply) makes it "
                      f"re-read everything: {e:.1f} s instead of {b:.1f} s.")
            else:
                print(f"   An unrelated request in between doesn't lose that ({e:.1f} s).")
        print(f"   Next turn: {f:.1f} s as Jarvis sends it now, {g:.1f} s if the earlier context is kept.")
        print(f"   Next turn after a memory pass and a pause: {h:.1f} s; after only a pause: {k:.1f} s.")
        if d < c * 0.6:
            print(f"   The tool definitions cost about {c - d:.1f} s per request.")

        if args.voice:
            print("\n2. Hearing and speaking (on this machine)")
            try:
                from .voice.engines import Transcriber, make_speaker

                start = time.monotonic()
                tts = make_speaker(settings)
                stt = Transcriber(settings.stt_model, settings.stt_device, settings.stt_compute)
                print(f"   Loading both: {time.monotonic() - start:.1f} s (once, at start-up)")
                line = "Tomorrow you have the dentist at two in the afternoon, sir."
                start = time.monotonic()
                audio, rate = tts.synthesize(line)
                print(f"   Text-to-speech, one sentence: {time.monotonic() - start:.1f} s "
                      f"for {len(audio) / rate:.1f} s of speech")
                if rate != 16000:  # Whisper wants 16 kHz; a rough resample is fine for timing
                    import numpy as np

                    idx = np.linspace(0, len(audio) - 1, int(len(audio) * 16000 / rate)).astype(int)
                    audio = audio[idx]
                start = time.monotonic()
                heard = stt.transcribe(audio)
                print(f"   Speech-to-text ({settings.stt_model} on {settings.stt_device}): "
                      f"{time.monotonic() - start:.1f} s -> {heard!r}")
            except Exception as exc:
                print(f"   Couldn't test voice: {exc}")
        return 0

    sys.exit(asyncio.run(run()))


def _voice_engines(settings):
    from .voice.engines import Transcriber, WakeWordDetector, make_speaker

    print("Loading wake word, speech-to-text and voice...")
    wake = WakeWordDetector(settings.wake_model, settings.wake_threshold)
    stt = Transcriber(settings.stt_model, settings.stt_device, settings.stt_compute)
    tts = make_speaker(settings)
    return wake, stt, tts


def _voice(args) -> None:
    """Talk to Jarvis with the PC's microphone and speakers."""
    if args.list_devices:
        from .voice.local import list_devices

        print(list_devices())
        return

    from .app import build
    from .voice.local import LocalEndpoint
    from .voice.session import RoomSession

    j = build()
    s = j.settings
    wake, stt, tts = _voice_engines(s)
    stt.vocabulary = j.memory.vocabulary  # spell known names right ("Cimi", not "Simi")
    from .config import _device

    endpoint = LocalEndpoint(
        name=args.room,
        input_device=_device(args.input) if args.input is not None else s.audio_input,
        output_device=_device(args.output) if args.output is not None else s.audio_output,
        barge_in=s.barge_in,
    )
    from datetime import datetime
    from zoneinfo import ZoneInfo

    hour = datetime.now(ZoneInfo(s.timezone)).hour
    part = "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"
    greeting = f"Good {part}, {s.user_name}. All systems are online."
    from .voice.endpointer import Endpointer

    session = RoomSession(endpoint, j.brain, wake, stt, tts,
                          followup_seconds=s.followup_seconds, greeting=greeting, pause=j.pause,
                          endpointer=Endpointer(silence_seconds=s.speech_pause,
                                                long_silence_seconds=s.speech_pause + 0.8))
    from .discord import make_discord_mute
    from .scheduler import Scheduler

    discord = make_discord_mute(s, on_change=j.pause.poke)
    if discord:
        j.pause.discord = discord
        discord.start()
    from .notify import make_notifier
    from .web import serve_web

    notifier = make_notifier(s)
    if notifier:
        j.gate.notifier = notifier.approval

    async def announce(text: str) -> None:
        await session.announce(text)        # spoken in the room
        if notifier:
            await notifier.announcement(text)  # and pushed to the phone

    scheduler = Scheduler(j, announce=announce, session=session.session_id)

    async def both() -> None:
        loop = asyncio.get_running_loop()
        default = loop.default_exception_handler

        def quiet(loop, context):  # Windows noise when LM Studio closes a kept-alive connection
            if isinstance(context.get("exception"), ConnectionResetError):
                return
            default(context)

        loop.set_exception_handler(quiet)
        await asyncio.gather(session.run(), scheduler.run(), serve_web(j, stt, tts))

    print('Ready. Say "Hey Jarvis". Ctrl+C to stop.')
    try:
        asyncio.run(both())
    except KeyboardInterrupt:
        print("\nStopped.")


def _discord(args) -> None:
    """Check the Discord connection: authorize if needed, then show mute changes for a minute."""
    import time

    from .config import load_settings
    from .discord import make_discord_mute

    s = load_settings()
    dm = make_discord_mute(s, on_change=lambda: print("  Discord is now",
                                                       {True: "MUTED: Jarvis stays awake",
                                                        False: "UNMUTED: Jarvis goes quiet if Discord holds the mic",
                                                        None: "not connected"}[dm.muted]))
    if dm is None:
        print("DISCORD_CLIENT_ID and DISCORD_CLIENT_SECRET aren't set in .env.")
        sys.exit(1)
    print("Connecting to Discord. If a popup appears in Discord, click Authorize.")
    dm.start()
    for _ in range(60):
        time.sleep(1)
        if dm.status == "connected":
            break
    if dm.status != "connected":
        print("Couldn't connect:", dm.status)
        sys.exit(1)
    print("Connected. Toggle mute in Discord a few times; watching for 60 seconds...")
    time.sleep(60)
    dm.stop()
    print("Done.")


BACKUP_FILES = ("jarvis.db", "pronunciations.json", "model_profile.json")


def _backup(args) -> None:
    """Save Jarvis's memory to one zip (safe while he's running), e.g. to move him to the server."""
    import sqlite3
    import tempfile
    import zipfile
    from pathlib import Path

    from .config import load_settings

    s = load_settings()
    out = Path(args.file).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "jarvis.db"
        src = sqlite3.connect(s.db_path)
        dst = sqlite3.connect(copy)
        src.backup(dst)  # a consistent snapshot even mid-write
        dst.close()
        src.close()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(copy, "jarvis.db")
            for name in BACKUP_FILES[1:]:
                if (s.data_dir / name).exists():
                    z.write(s.data_dir / name, name)
    print(f"Backed up to {out}")


def _restore(args) -> None:
    """Replace this Jarvis's memory with a backup zip. Stop the service first."""
    import shutil
    import zipfile
    from pathlib import Path

    from .config import load_settings

    s = load_settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.file) as z:
        names = [n for n in z.namelist() if n in BACKUP_FILES]
        if "jarvis.db" not in names:
            print("That zip has no jarvis.db in it.")
            sys.exit(1)
        if s.db_path.exists():
            keep = s.db_path.with_suffix(".db.before-restore")
            shutil.copy2(s.db_path, keep)
            print(f"Kept the old database as {keep}")
        for suffix in ("-wal", "-shm"):
            Path(str(s.db_path) + suffix).unlink(missing_ok=True)
        for name in names:
            z.extract(name, s.data_dir)
    print(f"Restored {', '.join(names)} into {s.data_dir}")


def _download_models(args) -> None:
    """Fetch the speech models now, so the first spoken request isn't slow (used by the installer)."""
    from .config import load_settings

    s = load_settings()
    print(f"Speech-to-text: {s.stt_model} ...")
    from faster_whisper import WhisperModel

    WhisperModel(s.stt_model, device=s.stt_device, compute_type=s.stt_compute)
    if s.tts_engine == "kokoro":
        from .voice.engines import download_kokoro

        print("Voice: Kokoro ...")
        download_kokoro(s.data_dir / "voices")
    print("Models ready.")


def _say(args) -> None:
    """Speak a sentence through the PC speakers (tests the voice on its own)."""
    from .config import load_settings
    from .voice.engines import make_speaker
    import sounddevice as sd

    s = load_settings()
    tts = make_speaker(s, voice=args.voice, speed=args.speed)
    audio, rate = tts.synthesize(" ".join(args.text))
    sd.play(audio, samplerate=rate, device=s.audio_output, blocking=True)


def _audition(args) -> None:
    """Play a sample in each British male Kokoro voice so you can pick one."""
    from .config import load_settings
    from .voice.engines import KOKORO_BRITISH_MALE, make_speaker
    import sounddevice as sd

    s = load_settings()
    s.tts_engine = "kokoro"
    for i, voice in enumerate(KOKORO_BRITISH_MALE, 1):
        tts = make_speaker(s, voice=voice, speed=args.speed)
        line = (f"Voice {i}, {voice.split('_')[1].title()}. Good evening, sir. Your four o'clock "
                "has been moved to five, and I've taken the liberty of starting the kettle.")
        print(f"{i}. {voice}")
        audio, rate = tts.synthesize(line)
        sd.play(audio, samplerate=rate, device=s.audio_output, blocking=True)


def _hear(args) -> None:
    """Record a few seconds from the PC mic and print what Whisper heard."""
    from .config import load_settings
    from .voice import SAMPLE_RATE
    from .voice.engines import Transcriber
    from .voice.endpointer import frame_dbfs
    import sounddevice as sd

    s = load_settings()
    stt = Transcriber(s.stt_model, s.stt_device, s.stt_compute)
    print(f"Recording {args.seconds} s... speak now.")
    audio = sd.rec(int(args.seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1,
                   dtype="int16", device=s.audio_input, blocking=True)[:, 0]
    print(f"Level: {frame_dbfs(audio):.1f} dBFS (speech is usually -35 to -15)")
    print(f"Heard: {stt.transcribe(audio)!r}")


def _import_calendar(args) -> None:
    from datetime import datetime
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from .config import load_settings
    from .events import find_export, import_path
    from .memory import Memory
    from .routines import agenda_text

    s = load_settings()
    m = Memory(s.db_path, tz=s.timezone)
    tz = ZoneInfo(s.timezone)
    if args.remove:
        n = m._query("SELECT COUNT(*) AS n FROM events WHERE calendar=?", (args.remove,))[0]["n"]
        m._exec("DELETE FROM events WHERE calendar=?", (args.remove,))
        print(f"Removed {n} events from the calendar {args.remove!r}.")
        return
    project = Path.cwd()
    path = Path(args.path) if args.path else find_export(
        [project.parent, project, Path.home() / "Downloads"])
    if not path or not path.exists():
        print("No calendar export found. Put the Google .zip (or an .ics file) in the Jarvis folder.")
        sys.exit(1)
    print(f"Importing {path} ...")
    for r in import_path(m, path, tz):
        print(f"  {r['calendar']}: {r['events']} events ({r['repeating']} repeating), {r['skipped']} skipped")
    print("Calendars now:", ", ".join(
        f"{row['calendar']} ({row['n']})" for row in
        m._query("SELECT calendar, COUNT(*) AS n FROM events GROUP BY calendar")))
    today = datetime.now(tz).date()
    print("\nThe next 7 days:")
    print(agenda_text(m, tz, today, 7, today))


def _facts(args) -> None:
    from .config import load_settings
    from .memory import Memory

    _s = load_settings(); m = Memory(_s.db_path, tz=_s.timezone)
    if args.add:
        print(f"Added fact #{m.add_fact(' '.join(args.add))}")
    elif args.remove is not None:
        print("Removed." if m.remove_fact(args.remove) else "No such fact.")
    for f in m.list_facts():
        print(f"#{f['id']}: {f['text']}")


def _common(args) -> None:
    """What the user asks most, and what each kind of question took (direct, or which tools)."""
    import re as _re
    from collections import Counter, defaultdict
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz

    from .config import load_settings
    from .memory import Memory

    s = load_settings()
    m = Memory(s.db_path, tz=s.timezone)
    since = (_dt.now(_tz.utc) - _td(days=args.days)).isoformat(timespec="seconds")
    rows = m._query("SELECT session, role, content FROM messages WHERE created >= ? AND session NOT IN "
                    "('selftest','bench','eval') ORDER BY id", (since,))
    turns, cur = [], None
    for r in rows:
        if r["role"] == "user":
            cur = {"say": r["content"], "tools": []}
            turns.append(cur)
        elif r["role"] == "tool" and cur is not None:
            c = r["content"]
            if c.startswith("quick_command()"):
                cur["tools"].append("DIRECT")
            elif not c.startswith(("[promise check]", "[memory]", "[approval")):
                name = _re.match(r"(\w+)\(", c)
                if name:
                    cur["tools"].append(name.group(1))
    groups = defaultdict(list)
    for t in turns:
        key = "answered directly (no model)" if "DIRECT" in t["tools"] else (
            " + ".join(dict.fromkeys(t["tools"])) or "model only, no tools")
        groups[key].append(t["say"])
    print(f"{len(turns)} things you said in the last {args.days} days, by what answering them took:\n")
    for key, says in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        print(f"{len(says):4}  {key}")
        for say, n in Counter(" ".join(x.split())[:90] for x in says).most_common(args.examples):
            print(f"        {'(' + str(n) + 'x) ' if n > 1 else ''}{say}")


def _eval(args) -> None:
    import asyncio

    from .config import load_settings
    from .evals import previous_run, run, summary

    s = load_settings()
    print("Running behavior checks against the real model, in a sandbox copy (nothing real changes)...\n")
    report = asyncio.run(run(s, only=args.only, include_slow=args.all, memory_pass=not args.no_memory_pass))
    print(summary(report, previous_run(s, report["at"]) if args.compare or True else None))


def _prompt_size(args) -> None:
    """What one turn sends to the model, section by section."""
    import asyncio
    import json as _json
    import re as _re

    from .app import build

    j = build()
    loop = asyncio.new_event_loop()  # one loop for both calls: the model client is tied to it
    messages = loop.run_until_complete(j.brain.prepare_messages(args.question, "room:web", args.channel))
    tools = j.registry.schemas()
    est = lambda chars: chars / 3.6  # rough tokens; the true total comes from the model below

    def sections(text: str, title: str) -> list[tuple[str, int]]:
        parts = _re.split(r"\n(?=# )", text)
        out = []
        for i, part in enumerate(parts):
            head = part.splitlines()[0][:60] if part.strip() else "(empty)"
            out.append((head if part.startswith("# ") or i else f"{title}: start", len(part)))
        return out

    rows: list[tuple[str, int]] = []
    rows += [("SYSTEM " + h, c) for h, c in sections(messages[0]["content"], "persona")]
    tool_chars = len(_json.dumps(tools))
    rows.append((f"TOOLS: {len(tools)} tool definitions", tool_chars))
    history = messages[1:-1]
    rows.append((f"HISTORY: {len(history)} earlier messages (last 30 min)", sum(len(m["content"] or "") for m in history)))
    last = messages[-1]["content"]
    ctx_text = last.split("</context>")[0].replace("<context>", "")
    rows += [("CONTEXT " + h, c) for h, c in sections(ctx_text, "context")]
    rows.append(("YOUR MESSAGE", len(last.split("</context>")[-1])))
    total = sum(c for _, c in rows)
    print(f"Prompt for {args.question!r} ({args.channel}):\n")
    for name, chars in sorted(rows, key=lambda r: -r[1]) if args.sort else rows:
        print(f"  {est(chars):7.0f} tokens  {100 * chars / total:4.1f}%  {name}")
    print(f"  {'-' * 7}\n  {est(total):7.0f} tokens estimated")
    biggest = sorted(tools, key=lambda t: -len(_json.dumps(t)))[:8]
    print("\nLargest tool definitions: " + ", ".join(
        f"{t['function']['name']} ({est(len(_json.dumps(t))):.0f})" for t in biggest))
    try:  # the real count, from the model itself
        resp = loop.run_until_complete(j.brain.client.chat.completions.create(
            model=j.settings.llm_model, messages=messages, tools=tools, max_tokens=1))
        print(f"\nThe model counts {resp.usage.prompt_tokens} prompt tokens.")
    except Exception as exc:
        print(f"\n(Couldn't ask the model for the exact count: {exc})")
    if args.cache_test:
        import time as _t

        def timed(msgs):
            t0 = _t.monotonic()
            loop.run_until_complete(j.brain.client.chat.completions.create(
                model=j.settings.llm_model, messages=msgs, tools=tools, max_tokens=1))
            return _t.monotonic() - t0

        other = loop.run_until_complete(j.brain.prepare_messages("what's on my shopping list?", "room:web",
                                                                 args.channel))
        system_only = [messages[0], {"role": "user", "content": "hi"}]
        print("\nPrompt reuse test (each is one model call, 1 token of reply):")
        print(f"  1. the whole prompt:                         {timed(messages):.2f} s")
        print(f"  2. exactly the same again:                   {timed(messages):.2f} s  (fast = reuse works)")
        print(f"  3. same rules and tools, different question: {timed(other):.2f} s  (fast = shared start reused)")
        print(f"  4. same rules and tools, almost no context:  {timed(system_only):.2f} s")
    if args.show:
        print("\n" + "=" * 60)
        for m in messages:
            print(f"--- {m['role'].upper()} ---\n{m['content']}\n")


def _speak_check(args) -> None:
    """Jarvis's real replies, and exactly how each would be said."""
    import re as _re

    from .config import load_settings
    from .memory import Memory
    from .voice.engines import phrases

    s = load_settings()
    m = Memory(s.db_path, tz=s.timezone)
    rows = m._query("SELECT session, content, created FROM messages WHERE role='assistant' "
                    "AND session NOT IN ('selftest','bench') ORDER BY id DESC LIMIT ?", (args.last,))
    leftovers = 0
    for r in reversed(rows):
        said = " | ".join(f"{w}" + (f"  [{p:.2f} s]" if p else "") for w, p in phrases(r["content"]))
        if said.replace("  [", "").strip() == r["content"].strip() and not args.all:
            continue
        odd = sorted(set(_re.findall(r"\S*[\d$%°#@&/~+=<>|\\]\S*", " ".join(w for w, _ in phrases(r["content"])))))
        leftovers += bool(odd)
        print(f"===== {r['created'][:16]}  [{r['session']}]")
        print(f"  WROTE: {r['content']}")
        print(f"  SAYS:  {said}")
        if odd:
            print(f"  ! still has digits or symbols: {', '.join(odd)}")
    print(f"\n{len(rows)} replies checked; {leftovers} with digits or symbols left over.")


def _trace(args) -> None:
    from .config import load_settings
    from .trace import show

    print(show(load_settings().data_dir / "llm-trace.jsonl", last=args.last, full=args.full))


def _approvals(args) -> None:
    from .app import build

    j = build()
    if args.approve is not None:
        print(asyncio.run(j.gate.approve(args.approve, j.context())))
    elif args.deny is not None:
        print(j.gate.deny(args.deny))
    for r in j.memory.pending_approvals():
        print(f"#{r['id']} {r['tool']} {r['args']} (requested {r['created']})")


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def _no_quick_edit() -> None:
    """Windows: clicking in the console starts text selection, which freezes all output until
    Esc is pressed. Turn that off for this window so the log keeps flowing."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        k32 = ctypes.windll.kernel32
        handle = k32.GetStdHandle(-10)  # console input
        mode = ctypes.c_uint32()
        if k32.GetConsoleMode(handle, ctypes.byref(mode)):
            k32.SetConsoleMode(handle, (mode.value & ~0x0040) | 0x0080)  # QuickEdit off, extended flags on
    except Exception:
        pass


def _log_to_file() -> None:
    """Also write the log straight to data/jarvis.log, so it never depends on the console."""
    from logging.handlers import RotatingFileHandler

    from .config import load_settings

    try:
        path = load_settings().data_dir / "jarvis.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        h = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        h.setFormatter(logging.Formatter(LOG_FORMAT))
        logging.getLogger().addHandler(h)
    except Exception as exc:
        logging.getLogger(__name__).warning("Couldn't open the log file: %s", exc)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    _no_quick_edit()
    p = argparse.ArgumentParser(prog="jarvis")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("chat", help="Talk to Jarvis in the terminal")
    c.add_argument("--session", default="default")
    c.add_argument("--voice", action="store_true", help="Reply as if speaking (short)")
    c.set_defaults(func=_chat)

    s = sub.add_parser("serve", help="Run the HTTP API")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.set_defaults(func=_serve)

    bn = sub.add_parser("bench", help="Measure where the time goes on a request")
    bn.add_argument("--voice", action="store_true", help="Also time speech-to-text and text-to-speech")
    bn.set_defaults(func=_bench)
    k = sub.add_parser("check", help="Test the link to the model and tool calling")
    k.set_defaults(func=_check)

    v = sub.add_parser("voice", help="Talk to Jarvis with the PC mic and speakers")
    v.add_argument("--room", default="pc", help="Name of this room")
    v.add_argument("--input", help="Microphone (name or index, see --list-devices)")
    v.add_argument("--output", help="Speakers (name or index)")
    v.add_argument("--list-devices", action="store_true")
    v.set_defaults(func=_voice)

    sy = sub.add_parser("say", help="Speak a sentence through the speakers")
    sy.add_argument("text", nargs="+")
    sy.add_argument("--voice")
    sy.add_argument("--speed", type=float)
    sy.set_defaults(func=_say)

    au = sub.add_parser("audition", help="Hear each British voice and pick one")
    au.add_argument("--speed", type=float, default=1.1)
    au.set_defaults(func=_audition)

    h = sub.add_parser("hear", help="Record from the mic and print what was heard")
    h.add_argument("--seconds", type=float, default=5)
    h.set_defaults(func=_hear)

    f = sub.add_parser("facts", help="List, add or remove key facts")
    f.add_argument("--add", nargs="+")
    f.add_argument("--remove", type=int)
    f.set_defaults(func=_facts)

    bk = sub.add_parser("backup", help="Save memory to a zip (safe while running)")
    bk.add_argument("file", nargs="?", default="jarvis-backup.zip")
    bk.set_defaults(func=_backup)
    rs = sub.add_parser("restore", help="Replace memory with a backup zip (stop Jarvis first)")
    rs.add_argument("file")
    rs.set_defaults(func=_restore)
    dm = sub.add_parser("download-models", help="Fetch the speech models now")
    dm.set_defaults(func=_download_models)

    dc = sub.add_parser("discord", help="Connect to Discord and show mute changes (setup check)")
    dc.set_defaults(func=_discord)

    ic = sub.add_parser("import-calendar", help="Import a Google calendar export (.zip) or .ics file")
    ic.add_argument("path", nargs="?", help="File to import (default: newest export in the Jarvis folder)")
    ic.add_argument("--remove", metavar="CALENDAR", help="Delete every event from this calendar instead")
    ic.set_defaults(func=_import_calendar)

    cm = sub.add_parser("common", help="What you ask most, and what answering it took")
    cm.add_argument("--days", type=int, default=30)
    cm.add_argument("--examples", type=int, default=6, help="examples per kind (default 6)")
    cm.set_defaults(func=_common)

    ev = sub.add_parser("eval", help="Behavior checks: real questions against the real model, in a sandbox")
    ev.add_argument("--only", default="", help="run only cases whose name contains this")
    ev.add_argument("--all", action="store_true", help="include slow cases (the full briefing)")
    ev.add_argument("--compare", action="store_true", help="compare with the previous run (always shown)")
    ev.add_argument("--no-memory-pass", action="store_true", help="skip the after-reply memory step")
    ev.set_defaults(func=_eval)

    ps = sub.add_parser("prompt-size", help="Show what one turn sends to the model, by section")
    ps.add_argument("question", nargs="?", default="what time is it?")
    ps.add_argument("--channel", default="voice", choices=["voice", "text"])
    ps.add_argument("--sort", action="store_true", help="largest sections first")
    ps.add_argument("--show", action="store_true", help="print the whole prompt too")
    ps.add_argument("--cache-test", action="store_true", help="time whether the model reuses the prompt's start")
    ps.set_defaults(func=_prompt_size)

    sc = sub.add_parser("speak-check", help="Show how recent replies would be spoken")
    sc.add_argument("--last", type=int, default=40, help="how many replies (default 40)")
    sc.add_argument("--all", action="store_true", help="include replies that need no changes")
    sc.set_defaults(func=_speak_check)

    tr = sub.add_parser("trace", help="Show what was sent to the model and what came back")
    tr.add_argument("--last", type=int, default=5, help="how many model calls (default 5)")
    tr.add_argument("--full", action="store_true", help="whole history and untrimmed text")
    tr.set_defaults(func=_trace)

    a = sub.add_parser("approvals", help="List, approve or deny pending actions")
    a.add_argument("--approve", type=int)
    a.add_argument("--deny", type=int)
    a.set_defaults(func=_approvals)

    args = p.parse_args()
    if args.cmd in ("voice", "chat", "serve"):
        _log_to_file()
    args.func(args)


if __name__ == "__main__":
    main()
