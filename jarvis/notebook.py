"""Jarvis's long-term notes: saved without being asked, found by meaning, kept up to date.

Two parts:

- Capture. After each exchange, a short separate model call reads what the user said and
  decides what is worth keeping: add a note, update one that's out of date, or nothing.
  It runs after the reply, so it never slows Jarvis down, and the conversation model no
  longer has to remember to save things while it's also answering.

- Search. Notes are found by keywords and, when an embedding model is set (EMBED_MODEL),
  by meaning too, so "travel documents" finds "the passport is in the blue folder".
  Without an embedding model, keyword search is used on its own.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import struct
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import interests, lessons, promises

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS exchange_vectors (
    message_id INTEGER PRIMARY KEY,         -- the user's message that starts the exchange
    model      TEXT NOT NULL,
    vec        BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS note_vectors (
    note_id INTEGER PRIMARY KEY,
    model   TEXT NOT NULL,
    text    TEXT NOT NULL,
    vec     BLOB NOT NULL
);
"""

CAPTURE_PROMPT = """You keep the long-term notes and the promise list of {user}'s home assistant, Jarvis.
Read the latest exchange and decide what, if anything, to record.
Right now it is {now}.

Save only things the user stated that will still be useful in weeks or months:
where things are kept, sizes and model numbers, people and pets and details about them,
what someone (a vet, doctor, plumber) told them, plans, preferences, how things in the
house work, decisions they've made.

Do not save:
- questions, small talk, or requests that were just answered
- calendar events, reminders, list items or tracker logs (the app already stores those)
- anything Jarvis said that the user didn't confirm
- passing moods, or what's happening only today
- promises (below), which go on the promise list instead

Promises are things the user says they will do themselves and haven't done yet: "I'll email
Julie the quote", "I need to call the vet back", "I have to pay the plumber Friday", "I owe Dave
$20". Not requests for Jarvis to do something, not things Jarvis just set a reminder or calendar
event for, and not vague wishes ("I should get in shape someday").
- text: what they'll do, starting with a verb, as it would follow "You said you'd": "email Julie the quote"
- when: only if they gave one, as a local "YYYY-MM-DD" for a day ("tomorrow", "Friday") or
  "YYYY-MM-DDTHH:MM" for a time ("by 3"); otherwise "" (Jarvis then asks in the morning briefing)
If the user says they've done one of the open promises, mark it done; if they say they no longer
need to, drop it.

Interests shape the morning briefing. If the user shows an ongoing interest (a game they play,
a stock or coin they own or follow, a hobby or topic they keep up with), record it as interest
(kind game, stock with the ticker as symbol, crypto with the coin as symbol, or topic). Only
lasting interests, not a one-off question. Asking for the latest news or updates on
something (patch notes for a game, how a stock is doing, a team's results) counts as an interest. If they say they've stopped or want less of one,
record interest_drop with its topic. Current interests: {interests}

If the user says which smart-home device or entity something is ("the back door is binary sensor
dot back door sensor intrusion"), record it as device_name, with the entity id written properly
(binary_sensor.back_door_sensor_intrusion), not as a note.

Lessons are how the user wants Jarvis to work, learned when they correct him or tell him how to
do something: "no, use NBA.com for stats", "when I say unlock the front door, run the toggle
script", "don't read the whole forecast, just the high", "stop calling the den the office".
Record each as lesson with when (the situation it applies to, e.g. "the user asks for NBA stats",
or "always") and do (what Jarvis should do, as an instruction to himself). Only real corrections
or standing instructions, not one-off requests. For a spoken shortcut ("when I say X, do Y"), put
the exact words X in phrase, and never put such a phrase (or a password or code word) in a note. Skip it if Jarvis already saved it (the reply
says so) or an existing lesson already says it. If the user says a lesson is wrong or no longer
wanted, record lesson_drop with its id. Current lessons:
{lessons}

Write each note as one standalone sentence that makes sense months later on its own:
use names instead of "he", "she" or "it", and include the details that matter.
If an existing note covers the same thing and is now out of date or incomplete, update it
instead of adding a new one. If an existing note is now wrong and there's nothing to replace
it with, delete it. Key facts are short lasting facts about the household that Jarvis always
sees; update one only if the user corrected it.

Existing key facts:
{facts}

Existing notes that may be related:
{notes}

Open promises:
{promises}

Reply with JSON only, no other text:
{{"actions": [
  {{"op": "add", "text": "..."}},
  {{"op": "update", "id": 12, "text": "..."}},
  {{"op": "delete", "id": 12}},
  {{"op": "update_fact", "id": 3, "text": "..."}},
  {{"op": "promise", "text": "...", "when": ""}},
  {{"op": "promise_done", "id": 4}},
  {{"op": "promise_drop", "id": 4}},
  {{"op": "device_name", "name": "Back door", "entity": "binary_sensor.back_door_sensor_intrusion"}},
  {{"op": "interest", "topic": "World of Warcraft", "kind": "game", "symbol": ""}},
  {{"op": "interest_drop", "topic": "Bitcoin"}},
  {{"op": "lesson", "when": "the user asks for NBA stats", "do": "use NBA.com"}},
  {{"op": "lesson", "when": "the user says a shortcut phrase", "do": "check whether the house is secure", "phrase": "the exact words"}},
  {{"op": "lesson_drop", "id": 2}}
]}}
Use {{"actions": []}} when there is nothing to save, which is most of the time."""

_STOP = set("""a an the is are was were be been to of and or in on at for with my me i you your it its this
that what when where who why how do does did can could would will shall should her his their our we they
he she him them please jarvis hey okay ok so just about any some there here have has had get got""".split())


def keywords(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", text.lower()) if w not in _STOP and len(w) > 2]


def _pack(vec: list[float]) -> bytes:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return struct.pack(f"{len(vec)}f", *(x / norm for x in vec))


def _unpack(blob: bytes) -> list[float]:
    return list(struct.unpack(f"{len(blob) // 4}f", blob))


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _ranked(qvec: list[float], vectors: dict[int, list[float]], top: int = 10) -> list[tuple[float, int]]:
    """(similarity, id) for the closest vectors, best first. Uses numpy when it's installed."""
    if not vectors:
        return []
    try:
        import numpy as np

        ids = list(vectors)
        sims = np.asarray([vectors[i] for i in ids], dtype=np.float32) @ np.asarray(qvec, dtype=np.float32)
        best = np.argsort(-sims)[:top]
        return [(float(sims[k]), ids[k]) for k in best]
    except ImportError:
        return sorted(((_dot(qvec, v), i) for i, v in vectors.items()), reverse=True)[:top]


class Notebook:
    def __init__(self, settings, memory, client):
        self.settings = settings
        self.memory = memory
        self.client = client
        self.model = settings.embed_model
        self._embed_off_until = 0.0
        self._tasks: set[asyncio.Task] = set()
        self.think_off: dict = {}  # the request fields that switch thinking off for this model
        self.home = None           # Home Assistant, to save device names the user mentions
        self._xv: dict[int, list[float]] = {}   # exchange vectors, cached
        self._xv_model = None
        memory._db.executescript(SCHEMA)
        promises.ensure_schema(memory)
        interests.ensure_schema(memory)
        lessons.ensure_schema(memory)

    # --- embeddings ------------------------------------------------------------
    def _prefix(self, kind: str) -> str:
        # nomic-embed models are trained with these prefixes and match much better with them
        if "nomic" in self.model.lower():
            return "search_query: " if kind == "query" else "search_document: "
        return ""

    async def _embed(self, texts: list[str], kind: str) -> list[list[float]] | None:
        if not self.model or time.monotonic() < self._embed_off_until or not texts:
            return None
        try:
            resp = await self.client.embeddings.create(
                model=self.model, input=[self._prefix(kind) + t for t in texts])
            return [d.embedding for d in resp.data]
        except Exception as exc:
            # Don't keep hammering a model that isn't loaded; try again in ten minutes.
            self._embed_off_until = time.monotonic() + 600
            log.warning("Embedding model %r failed (%s); using keyword search for now", self.model, exc)
            return None

    async def _vectors(self) -> dict[int, list[float]]:
        """Vectors for every note, embedding any that are new or have changed."""
        notes = {r["id"]: r["text"] for r in self.memory.list_notes(limit=5000)}
        have = {r["note_id"]: r for r in self.memory._query(
            "SELECT note_id, text, vec FROM note_vectors WHERE model=?", (self.model,))}
        stale = [i for i, t in notes.items() if i not in have or have[i]["text"] != t]
        for start in range(0, len(stale), 64):
            batch = stale[start:start + 64]
            vecs = await self._embed([notes[i] for i in batch], "document")
            if vecs is None:
                break
            for i, v in zip(batch, vecs):
                self.memory._exec(
                    "INSERT OR REPLACE INTO note_vectors(note_id, model, text, vec) VALUES (?, ?, ?, ?)",
                    (i, self.model, notes[i], _pack(v)))
        rows = self.memory._query("SELECT note_id, text, vec FROM note_vectors WHERE model=?", (self.model,))
        return {r["note_id"]: _unpack(r["vec"]) for r in rows
                if r["note_id"] in notes and notes[r["note_id"]] == r["text"]}

    # --- search ----------------------------------------------------------------
    async def search(self, query: str, limit: int = 5, strict: bool = False) -> list[dict]:
        """Notes matching the query by keywords and by meaning, best first.

        strict is for searches nobody asked for (the notes added to every prompt): only
        clear matches, so unrelated notes don't distract the model.
        """
        scores: dict[int, float] = {}
        words = keywords(query)
        if words:
            for rank, row in enumerate(self.memory.search_notes(" ".join(words), limit=10)):
                scores[row["id"]] = scores.get(row["id"], 0) + 1 / (60 + rank)
        qvec = await self._embed([query], "query")
        if qvec:
            vectors = await self._vectors()
            floor = self.settings.embed_min_similarity + (0.05 if strict else 0)
            for rank, (sim, i) in enumerate(_ranked(qvec[0], vectors)):
                if sim >= floor:
                    scores[i] = scores.get(i, 0) + 1 / (60 + rank) + sim / 100
        best = sorted(scores, key=scores.get, reverse=True)[:limit]
        out = []
        for i in best:
            row = self.memory.get_note(i)
            if row:
                out.append({"id": row["id"], "text": row["text"], "created": row["created"]})
        return out

    # --- past conversations ------------------------------------------------------
    def exchanges(self, where: str = "", params: tuple = (), limit: int = 50, order: str = "DESC") -> list[dict]:
        """What the user said and what Jarvis answered, as pairs, from every device (during a turn,
        only the conversations the person talking may use, like their notes: people.py)."""
        from .people import visible_owners

        marks = ",".join("?" * len(SKIP_SESSIONS))
        owners = visible_owners()
        whose = f"AND u.person IN ({','.join('?' * len(owners))})" if owners is not None else ""
        rows = self.memory._query(
            f"""SELECT u.id, u.session, u.content AS said, u.created,
                   (SELECT a.content FROM messages a WHERE a.session = u.session AND a.role = 'assistant'
                    AND a.id > u.id ORDER BY a.id LIMIT 1) AS reply
                FROM messages u
                WHERE u.role = 'user' AND u.content NOT LIKE '[%' AND u.session NOT IN ({marks}) {whose} {where}
                ORDER BY u.id {order} LIMIT ?""",
            (*SKIP_SESSIONS, *(owners or ()), *params, limit))
        return [dict(r) for r in rows]

    async def _exchange_vectors(self, backfill: int = 0) -> dict[int, list[float]]:
        """Vectors for past exchanges, kept in memory; embeds up to `backfill` missing ones first.

        Requests pass backfill=0, so a live answer never waits on indexing; the background pass
        after each exchange does the indexing.
        """
        if self._xv_model != self.model:  # read from disk once; new vectors are added as they're made
            self._xv = {r["message_id"]: _unpack(r["vec"]) for r in self.memory._query(
                "SELECT message_id, vec FROM exchange_vectors WHERE model=?", (self.model,))}
            self._xv_model = self.model
        missing = []
        if backfill:
            marks = ",".join("?" * len(SKIP_SESSIONS))
            ids = [r["id"] for r in self.memory._query(
                f"""SELECT u.id FROM messages u LEFT JOIN exchange_vectors v ON v.message_id = u.id AND v.model = ?
                    WHERE u.role = 'user' AND u.content NOT LIKE '[%' AND u.session NOT IN ({marks})
                      AND v.message_id IS NULL ORDER BY u.id DESC LIMIT ?""",
                (self.model, *SKIP_SESSIONS, backfill))]
            if ids:
                marks2 = ",".join("?" * len(ids))
                missing = [x for x in self.exchanges(f"AND u.id IN ({marks2})", tuple(ids), limit=len(ids)) if x["reply"]]
        for start in range(0, len(missing), 64):
            batch = missing[start:start + 64]
            vecs = await self._embed([_exchange_text(x) for x in batch], "document")
            if vecs is None:
                break
            for x, v in zip(batch, vecs):
                packed = _pack(v)
                self.memory._exec("INSERT OR REPLACE INTO exchange_vectors(message_id, model, vec) VALUES (?, ?, ?)",
                                  (x["id"], self.model, packed))
                self._xv[x["id"]] = _unpack(packed)
        return self._xv

    async def search_conversations(self, query: str, limit: int = 5, before: str | None = None,
                                   strict: bool = False) -> list[dict]:
        """Past exchanges about something, by keywords and by meaning, best first.

        before (an ISO time) leaves out the conversation still in view; strict is for searches
        nobody asked for, so only clear matches come back.
        """
        cutoff = ("AND u.created < ?", (before,)) if before else ("", ())
        scores: dict[int, float] = {}
        words = keywords(query)
        if words and not strict:
            like = " OR ".join("instr(lower(u.content), ?) > 0" for _ in words)
            cands = self.exchanges(f"AND ({like}) {cutoff[0]}", (*words, *cutoff[1]), limit=300)
            ranked = sorted(cands, key=lambda x: -sum(w in f"{x['said']} {x['reply'] or ''}".lower() for w in words))
            for rank, x in enumerate(ranked[:10]):
                scores[x["id"]] = 1 / (60 + rank)
        qvec = await self._embed([query], "query")
        if qvec:
            vectors = await self._exchange_vectors(backfill=0 if strict else 32)
            floor = self.settings.embed_min_similarity + (0.1 if strict else 0)
            for rank, (sim, i) in enumerate(_ranked(qvec[0], vectors)):
                if sim >= floor:
                    scores[i] = scores.get(i, 0) + 1 / (60 + rank) + sim / 100
        if not scores:
            return []
        ids = sorted(scores, key=scores.get, reverse=True)
        marks = ",".join("?" * len(ids))
        found = {x["id"]: x for x in self.exchanges(f"AND u.id IN ({marks}) {cutoff[0]}", (*ids, *cutoff[1]),
                                                   limit=len(ids))}
        return [found[i] for i in ids if i in found][:limit]

    def on_day(self, day: str, limit: int = 40) -> list[dict]:
        """Everything said on a local day, in order."""
        tz = ZoneInfo(self.settings.timezone)
        start = datetime.combine(datetime.fromisoformat(day).date(), datetime.min.time(), tz)
        lo = start.astimezone(ZoneInfo("UTC")).isoformat(timespec="seconds")
        hi = (start + timedelta(days=1)).astimezone(ZoneInfo("UTC")).isoformat(timespec="seconds")
        return self.exchanges("AND u.created >= ? AND u.created < ?", (lo, hi), limit=limit, order="ASC")

    def describe(self, x: dict, with_day: bool = True) -> str:
        """One exchange as a line for the model: when, where, what was said."""
        tz = ZoneInfo(self.settings.timezone)
        at = datetime.fromisoformat(x["created"]).astimezone(tz)
        when = at.strftime("%a %d %b %I:%M %p" if with_day else "%I:%M %p").replace(" 0", " ")
        where = "spoken" if x["session"].startswith("room:") else "typed"
        reply = " ".join((x["reply"] or "(no reply)").split())
        return f"[{when}, {where}] User: {x['said'][:300]} | Jarvis: {reply[:300]}"

    # --- capture ---------------------------------------------------------------
    def after_turn(self, user_text: str, reply: str, session: str | None = None) -> None:
        """Start the capture pass in the background; the caller doesn't wait for it."""
        if not self.settings.auto_memory or len(user_text.split()) < 3 or user_text.startswith("["):
            return
        task = asyncio.create_task(self._capture(user_text, reply, session))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def wait(self) -> None:
        """Finish any capture passes still running (tests, shutdown)."""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _capture(self, user_text: str, reply: str, session: str | None = None) -> list[str]:
        started = time.monotonic()
        try:
            related = await self.search(user_text, limit=6)
            facts = self.memory.list_facts()
            tz = ZoneInfo(self.settings.timezone)
            prompt = CAPTURE_PROMPT.format(
                user=self.settings.user_name,
                now=datetime.now(tz).strftime("%A %Y-%m-%d %I:%M %p"),
                promises="\n".join(promises.summary_lines(self.memory, tz)) or "(none)",
                interests=", ".join(f"{i['topic']} ({i['kind']})" for i in interests.all_interests(self.memory))
                or "(none yet)",
                facts="\n".join(f"#{f['id']}: {f['text']}" for f in facts) or "(none)",
                notes="\n".join(f"#{n['id']}: {n['text']}" for n in related) or "(none)",
                lessons="\n".join(f"#{r['id']}: when {r['situation']}: {r['lesson']}"
                                  for r in lessons.all_lessons(self.memory)) or "(none yet)",
            )
            extra = {**self.settings.llm_extra_body, **self.think_off}
            messages = [{"role": "system", "content": prompt},
                        {"role": "user", "content": f"User said: {user_text}\nJarvis replied: {reply}"}]
            call_started = time.monotonic()
            resp = await self.client.chat.completions.create(
                model=self.settings.llm_model, messages=messages,
                temperature=0, max_tokens=400, extra_body=extra or None,
            )
            if getattr(self.settings, "llm_trace", False):
                from .trace import record

                record(self.settings.data_dir / "llm-trace.jsonl", f"memory pass ({session or '-'})", 1, messages,
                       None, resp, time.monotonic() - call_started, keep_system=True)
            actions = parse_actions(resp.choices[0].message.content or "")
            done = self.apply(actions, related)
            log.info("Memory (%.1f s): %s", time.monotonic() - started, "; ".join(done) or "nothing to save")
            if session:  # shown under the reply in the Chat tab
                for line in done:
                    self.memory.log(session, "tool", f"[memory] {line}")
            if self.model:  # index this exchange (and older ones, a batch at a time) for searching later
                await self._exchange_vectors(backfill=64)
            return done
        except Exception:
            log.exception("Saving notes after the turn failed")
            return []

    def apply(self, actions: list[dict], related: list[dict]) -> list[str]:
        """Carry out the capture pass's decisions, guarding against duplicates and wrong ids."""
        allowed = {n["id"] for n in related}
        facts = {f["id"] for f in self.memory.list_facts()}
        tz = ZoneInfo(self.settings.timezone)
        owed = {p["id"]: p for p in promises.open_promises(self.memory)}
        done = []
        for a in actions[:5]:
            op, text = a.get("op"), str(a.get("text") or "").strip()
            try:
                nid = int(a.get("id")) if a.get("id") is not None else None
            except (TypeError, ValueError):
                nid = None
            if op == "add" and text:
                dupe = next((n for n in related if _similar(n["text"], text)), None)
                if dupe:
                    continue
                new = self.memory.add_note(text)
                related.append({"id": new, "text": text})
                done.append(f"added note #{new}: {text}")
            elif op == "update" and text and nid in allowed:
                self.memory.update_note(nid, text)
                done.append(f"updated note #{nid}: {text}")
            elif op == "delete" and nid in allowed:
                self.memory.delete_note(nid)
                done.append(f"deleted note #{nid}")
            elif op == "update_fact" and text and nid in facts:
                self.memory.update_fact(nid, text)
                done.append(f"updated key fact #{nid}: {text}")
            elif op == "promise" and text:
                if any(_similar(p["text"], text) for p in owed.values()):
                    continue
                pid = promises.add(self.memory, text, str(a.get("when") or ""), tz)
                owed[pid] = promises.get(self.memory, pid)
                when = promises.when_text(owed[pid], tz)
                done.append(f"promise #{pid}: {text}" + (f" ({when})" if when else " (next briefing)"))
            elif op == "device_name" and self.home and self.home.enabled and a.get("entity") and a.get("name"):
                eid = str(a["entity"]).strip().lower().replace(" ", "_")
                if re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", eid) and self.home.names().get(eid) != a["name"]:
                    self.home.set_name(eid, str(a["name"]))
                    done.append(f"named device {eid}: {a['name']}")
            elif op == "interest" and a.get("topic"):
                new = interests.add_interest(self.memory, str(a["topic"]), str(a.get("kind") or "topic"),
                                             str(a.get("symbol") or ""))
                if new:
                    done.append(f"interest: {a['topic']} ({a.get('kind') or 'topic'})")
            elif op == "interest_drop" and a.get("topic"):
                gone = interests.remove_interest(self.memory, str(a["topic"]))
                if gone:
                    done.append(f"dropped interest: {', '.join(gone)}")
            elif op == "lesson" and a.get("when") and a.get("do"):
                try:
                    lid, new = lessons.add(self.memory, str(a["when"]), str(a["do"]), phrase=str(a.get("phrase") or ""))
                    done.append(f"{'lesson' if new else 'updated lesson'} #{lid}: when {a['when']}: {a['do']}")
                except ValueError:
                    pass
            elif op == "lesson_drop" and isinstance(a.get("id"), int):
                if lessons.delete(self.memory, a["id"]):
                    done.append(f"dropped lesson #{a['id']}")
            elif op in ("promise_done", "promise_drop") and nid in owed:
                status = "done" if op == "promise_done" else "dropped"
                promises.close(self.memory, nid, status)
                done.append(f"promise #{nid} {status}")
        return done


SKIP_SESSIONS = ("selftest", "bench")


def _exchange_text(x: dict) -> str:
    return f"User: {x['said']}\nJarvis: {x['reply'] or ''}"[:1200]


def parse_actions(raw: str) -> list[dict]:
    """The actions list from the model's reply, tolerating code fences and stray text."""
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return []
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return []
    actions = data.get("actions") if isinstance(data, dict) else None
    return [a for a in actions if isinstance(a, dict)] if isinstance(actions, list) else []


def _similar(a: str, b: str) -> bool:
    wa, wb = set(keywords(a)), set(keywords(b))
    if not wa or not wb:
        return a.strip().lower() == b.strip().lower()
    return len(wa & wb) / len(wa | wb) >= 0.8
