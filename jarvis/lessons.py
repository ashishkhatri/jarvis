"""Lessons: how the user wants things done, learned from their corrections.

A note is a fact ("the spare key is in the garage"). A lesson is a way of working: "when I ask
for game stats, use NBA.com", "when I say unlock the front door, run the toggle script", "don't
read me the whole forecast, just the high and the rain". Each has a situation (when it applies)
and what to do.

Lessons are learned two ways: Jarvis saves one himself when he's corrected (learn_lesson), and
the after-reply memory step catches corrections he missed. Before each reply, the lessons that
fit the message (by words and by meaning) go into his context, and a lesson that fits a common
question means the question goes to the model, so the lesson can change the answer. Ones whose
situation is "always" apply to everything. The user can see, edit and delete them all on the
More page.

What lessons can't do: override safety rules in code (approvals, no false "done"). Those hold
whatever a lesson says.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS lessons (
    id        INTEGER PRIMARY KEY,
    situation TEXT NOT NULL,                -- when it applies; 'always' for everything
    lesson    TEXT NOT NULL,                -- what to do
    source    TEXT NOT NULL DEFAULT '',     -- what the user said that taught it
    created   TEXT NOT NULL,
    updated   TEXT NOT NULL,
    used      INTEGER NOT NULL DEFAULT 0,
    last_used TEXT
);
CREATE TABLE IF NOT EXISTS lesson_vectors (
    lesson_id INTEGER PRIMARY KEY,
    model     TEXT NOT NULL,
    text      TEXT NOT NULL,
    vec       BLOB NOT NULL
);
"""
ALWAYS = {"always", "everything", "all the time", "any time", "anytime", "every reply", "in general"}
MAX_IN_CONTEXT = 6
PHRASE_MATCH = 0.8  # how close spoken words must be to a shortcut phrase (1.0 = exact)
# Words that describe the situation rather than appear in it: "the user asks about the weather".
_META = {"user", "users", "asks", "ask", "asking", "says", "say", "saying", "wants", "want", "tells", "tell",
         "mentions", "mention", "requests", "request", "talks", "talk", "anything", "something", "question",
         "questions", "jarvis", "him", "me", "i'm", "he", "she"}


def ensure_schema(memory) -> None:
    memory._db.executescript(SCHEMA)
    cols = {r[1] for r in memory._query("PRAGMA table_info(lessons)")}
    if "phrase" not in cols:  # spoken shortcuts: "when I say <phrase>, do this"
        memory._exec("ALTER TABLE lessons ADD COLUMN phrase TEXT")
        for r in memory._query("SELECT id, situation FROM lessons"):
            p = phrase_in(r["situation"])
            if p:
                memory._exec("UPDATE lessons SET phrase=? WHERE id=?", (p, r["id"]))


_QUOTED = re.compile(r"\b(?:say|says|saying|said)\b[^\"“'‘]{0,20}[\"“'‘]([^\"”'’]{3,80})[\"”'’]", re.IGNORECASE)


def phrase_in(situation: str) -> str | None:
    """The words of a spoken shortcut in a situation like: the user says 'dingo the didgeridoo'."""
    m = _QUOTED.search(situation or "")
    return m.group(1).strip() if m else None


def _letters(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s.lower()).split())


def phrase_for(memory, said: str) -> dict | None:
    """The spoken-shortcut lesson these words are, if any. Speech recognition garbles words
    ('dingo the digiredo'), so it's a close match on the whole sentence, not just shared words:
    'dingo ate my dog' isn't it."""
    from difflib import SequenceMatcher

    from .intents import _core

    words = _letters(_core(said))
    if not words:
        return None
    best, best_r = None, 0.0
    for r in all_lessons(memory):
        if not r.get("phrase"):
            continue
        target = _letters(r["phrase"])
        ratio = SequenceMatcher(None, words, target).ratio()
        if ratio > best_r:
            best, best_r = r, ratio
    return best if best is not None and best_r >= PHRASE_MATCH else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s']", " ", s.lower()).split())


def all_lessons(memory) -> list[dict]:
    ensure_schema(memory)
    return [dict(r) for r in memory._query("SELECT * FROM lessons ORDER BY id")]


def add(memory, situation: str, lesson: str, source: str = "", phrase: str = "") -> tuple[int, bool]:
    """Save a lesson; one with the same situation is updated instead. (id, new?)"""
    ensure_schema(memory)
    situation, lesson = situation.strip().rstrip("."), lesson.strip()
    phrase = (phrase or phrase_in(situation) or "").strip().strip("\"'“”‘’") or None
    if not situation or not lesson:
        raise ValueError("a lesson needs both when it applies and what to do")
    if _norm(situation) in ALWAYS:
        situation = "always"
    for row in all_lessons(memory):
        if _norm(row["situation"]) == _norm(situation) or _norm(row["lesson"]) == _norm(lesson):
            memory._exec("UPDATE lessons SET situation=?, lesson=?, source=?, phrase=?, updated=? WHERE id=?",
                         (situation, lesson, source or row["source"], phrase or row.get("phrase"), _now(), row["id"]))
            return row["id"], False
    cur = memory._exec("INSERT INTO lessons(situation, lesson, source, phrase, created, updated) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (situation, lesson, source, phrase, _now(), _now()))
    return cur.lastrowid, True


def update(memory, lesson_id: int, situation: str | None = None, lesson: str | None = None) -> bool:
    row = memory._query("SELECT * FROM lessons WHERE id=?", (lesson_id,))
    if not row:
        return False
    memory._exec("UPDATE lessons SET situation=?, lesson=?, updated=? WHERE id=?",
                 (situation or row[0]["situation"], lesson or row[0]["lesson"], _now(), lesson_id))
    return True


def delete(memory, lesson_id: int) -> bool:
    """Remove a lesson. A deleted shortcut phrase stays private: it's still kept out of
    everything sent to the model, and notes that mention it are deleted."""
    ensure_schema(memory)
    row = memory._query("SELECT * FROM lessons WHERE id=?", (lesson_id,))
    if not row:
        return False
    phrase = dict(row[0]).get("phrase")
    memory._exec("DELETE FROM lessons WHERE id=?", (lesson_id,))
    memory._exec("DELETE FROM lesson_vectors WHERE lesson_id=?", (lesson_id,))
    if phrase:
        gone = set(json.loads(memory.get("forgotten_phrases") or "[]")) | {phrase}
        memory.put("forgotten_phrases", json.dumps(sorted(gone)))
        pat = _phrase_pattern(phrase)
        for n in memory.list_notes(limit=5000):
            if pat.search(n["text"]):
                memory.delete_note(n["id"])
    return True


def _recover_old_phrases(memory) -> None:
    """Shortcuts deleted before phrases were tracked: find them in the record of what was
    learned (the learn_lesson calls and memory-step lines in the message log). Once."""
    if memory.get("forgotten_phrases_recovered"):
        return
    found = set()
    for r in memory._query("SELECT content FROM messages WHERE role='tool' AND "
                           "(content LIKE 'learn_lesson(%' OR content LIKE '[memory] %lesson%')"):
        c = r["content"]
        m = re.search(r'"phrase":\s*"([^"]{3,80})"', c)
        text = c.replace('\\"', '"')
        p = m.group(1) if m else phrase_in(text)
        if not p:  # unquoted: when the user says dingo the didgeridoo: ...
            u = re.search(r"\bsays?\s+([A-Za-z][A-Za-z' -]{2,60}?)\s*(?:[,:\"]|$)", text)
            p = u.group(1) if u else None
        if p:
            found.add(p.strip())
    if found:
        gone = set(json.loads(memory.get("forgotten_phrases") or "[]")) | found
        memory.put("forgotten_phrases", json.dumps(sorted(gone)))
    memory.put("forgotten_phrases_recovered", "1")


def private_phrases(memory) -> list[str]:
    """Shortcut phrases, current and deleted: never shown to the model."""
    ensure_schema(memory)
    _recover_old_phrases(memory)
    live = [r["phrase"] for r in memory._query("SELECT phrase FROM lessons WHERE phrase IS NOT NULL")]
    return sorted(set(live) | set(json.loads(memory.get("forgotten_phrases") or "[]")), key=len, reverse=True)


def _phrase_pattern(phrase: str) -> re.Pattern:
    words = [re.escape(w) for w in re.findall(r"[A-Za-z0-9']+", phrase)]
    return re.compile(r"\b" + r"[\s,.!?\"'“”‘’-]+".join(words) + r"\b", re.IGNORECASE)


def scrub(text: str, phrases: list[str]) -> str:
    for p in phrases:
        text = _phrase_pattern(p).sub("[private phrase]", text)
    return text


def _text(row: dict) -> str:
    return f"{row['situation']}: {row['lesson']}"


async def find(notebook, memory, query: str, limit: int = MAX_IN_CONTEXT) -> tuple[list[dict], bool]:
    """(the lessons for this message, whether one is specifically about it).

    'always' lessons are always included; others when their situation fits the message by
    shared words or by meaning."""
    from .notebook import _pack, _ranked, _unpack, keywords

    rows = all_lessons(memory)
    if not rows:
        return [], False
    # Spoken shortcuts are matched in code (phrase_for), never shown to the model: otherwise it
    # judges every sentence against the phrase, and says the phrase out loud.
    rows = [r for r in rows if not r.get("phrase")]
    always = [r for r in rows if r["situation"] == "always"]
    others = {r["id"]: r for r in rows if r["situation"] != "always"}
    scores: dict[int, float] = {}
    said = set(keywords(query))
    for i, r in others.items():
        sit = set(keywords(r["situation"])) - _META
        if sit and len(said & sit) / len(sit) >= 0.6:  # most of the situation's words are in the message
            scores[i] = 1.0 + len(said & sit) / 10
    if notebook is not None and others:
        qvec = await notebook._embed([query], "query")
        if qvec:
            model = notebook.model
            have = {r["lesson_id"]: r for r in memory._query(
                "SELECT lesson_id, text, vec FROM lesson_vectors WHERE model=?", (model,))}
            stale = [i for i, r in others.items() if i not in have or have[i]["text"] != r["situation"]]
            if stale:
                vecs = await notebook._embed([others[i]["situation"] for i in stale], "document")
                for i, v in zip(stale, vecs or []):
                    memory._exec("INSERT OR REPLACE INTO lesson_vectors(lesson_id, model, text, vec) "
                                 "VALUES (?, ?, ?, ?)", (i, model, others[i]["situation"], _pack(v)))
            vectors = {r["lesson_id"]: _unpack(r["vec"]) for r in memory._query(
                "SELECT lesson_id, text, vec FROM lesson_vectors WHERE model=?", (model,))
                if r["lesson_id"] in others and others[r["lesson_id"]]["situation"] == r["text"]}
            floor = notebook.settings.embed_min_similarity + 0.1  # only clear matches
            for sim, i in _ranked(qvec[0], vectors):
                if sim >= floor:
                    scores[i] = max(scores.get(i, 0), sim)
    picked = [others[i] for i in sorted(scores, key=scores.get, reverse=True)][:limit]
    for r in picked:
        memory._exec("UPDATE lessons SET used=used+1, last_used=? WHERE id=?", (_now(), r["id"]))
    return always[:limit] + picked, bool(picked)


def name_words(name: str, people: set[str] = frozenset()) -> list[str]:
    """The words that pick out a named thing ("Ashish's Prilosec" -> prilosec): a person's
    name only says whose it is, so lessons about the thing count whoever's words they use."""
    from .notebook import keywords

    words = [w[:-2] if w.endswith("'s") else w for w in keywords(name)]
    return [w for w in words if w not in people and w not in _META]


def _mentions(text: str, words: list[str]) -> bool:
    found = set(re.findall(r"[a-z0-9]+", text.lower().replace("'s", "")))
    return bool(words) and all(w in found for w in words)


def about(memory, name: str, people: set[str] = frozenset()) -> list[dict]:
    """Lessons that mention a thing by name: in when they apply or in what to do."""
    words = name_words(name, people)
    return [r for r in all_lessons(memory)
            if not r.get("phrase") and _mentions(r["situation"] + " " + r["lesson"], words)]


def notes_about(memory, name: str, people: set[str] = frozenset(), limit: int = 5) -> list[dict]:
    """Notes that mention a thing by name (only the ones whoever's talking may see)."""
    words = name_words(name, people)
    return [dict(n) for n in memory.list_notes(limit=5000) if _mentions(n["text"], words)][:limit]


def context_block(found: list[dict]) -> str:
    if not found:
        return ""
    lines = [f"- [lesson #{r['id']}] " + (r["lesson"] if r["situation"] == "always"
                                           else f"When {r['situation']}: {r['lesson']}") for r in found]
    return ("Lessons (the user taught you these by correcting you; follow them unless they're asking "
            "for something different now)\n" + "\n".join(lines))


def register_lesson_tools(registry, memory) -> None:
    @registry.register(
        "learn_lesson",
        "Save how the user wants something done, so you do it that way from now on. Use it when they "
        "correct you or say 'next time', 'always', 'never', 'when I say X, do Y', 'use this source'. "
        "'when' is the situation it applies to ('the user asks for NBA stats', 'the user says unlock the "
        "front door'), or 'always'. 'do' is what to do instead, as an instruction to yourself. For a spoken "
        "shortcut ('when I say X, do Y'), put the exact words X in 'phrase': Jarvis then does Y whenever "
        "they say it, matched in code, and never mentions the phrase.",
        {"type": "object", "properties": {"when": {"type": "string"}, "do": {"type": "string"},
                                          "phrase": {"type": "string"}},
         "required": ["when", "do"]},
    )
    async def learn_lesson(ctx, when: str, do: str, phrase: str = "") -> str:
        try:
            lid, new = add(memory, when, do, phrase=phrase)
        except ValueError as exc:
            return f"Error: {exc}"
        return f"{'Learned' if new else 'Updated'} lesson #{lid}: when {when}: {do}"

    @registry.register(
        "forget_lesson",
        "Remove a lesson the user no longer wants (its number is in your context as [lesson #N]).",
        {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
    )
    async def forget_lesson(ctx, id: int) -> str:
        return f"Forgot lesson #{id}." if delete(memory, int(id)) else f"There's no lesson #{id}."
