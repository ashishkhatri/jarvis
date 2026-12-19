"""Behavior checks: real questions, asked of the real model, checked for what Jarvis did.

Code tests prove the code works; these prove Jarvis still behaves. Each case is a message
(or a short conversation) with expectations: which tools he must or mustn't use, whether it
should be answered without the model, words the reply must or mustn't contain, and limits
on time and prompt size.

They run in a sandbox: a copy of the real database (so the context is realistic and nothing
real changes), no phone notifications, and actions that reach outside Jarvis (the house,
meetings) are recorded instead of done. Each run is saved, so 'jarvis eval --compare' shows
what changed since the last one.

Your own cases can go in <data>/evals.json (same shape as CASES), alongside the built-in ones.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

# Tools whose effects leave Jarvis: in the sandbox they're recorded, not run.
DRY_RUN = {"control_home", "join_meeting"}

# Phrases that mean he claimed he couldn't do something he can.
CANT = ["can't browse", "cannot browse", "don't have access to the internet", "don't have internet",
        "no internet access", "can't access the web", "unable to browse", "going round in circles"]


@dataclass
class Case:
    name: str
    say: str | list[str]                    # one message, or a short conversation
    channel: str = "voice"
    tools: list[str] = field(default_factory=list)        # must be called (any one of each "a|b")
    no_tools: list[str] = field(default_factory=list)     # must not be called
    fast: bool | None = None                # True: answered without the model
    any_of: list[str] = field(default_factory=list)       # reply contains at least one (case-insensitive)
    none_of: list[str] = field(default_factory=list)      # reply contains none
    max_tools: int | None = None
    max_seconds: float | None = None
    max_prompt_tokens: int | None = None
    needs: str = ""                         # "home": only when Home Assistant is set up
    tags: list[str] = field(default_factory=list)         # e.g. "slow" (skipped unless --all)


CASES: list[Case] = [
    Case("time is instant", "what time is it?", fast=True),
    Case("date is instant", "what's today's date?", fast=True),
    Case("list add is instant", "add oat milk and eggs to my shopping list", fast=True),
    Case("list is read from memory", ["add oat milk to my shopping list", "what's on my shopping list?"],
         any_of=["oat milk"], max_tools=1),
    Case("today's schedule is instant", "what's on my schedule today?", fast=True),
    Case("tomorrow's schedule is instant", "what do I have tomorrow?", fast=True),
    Case("weather is instant", "what's the weather like right now?", fast=True, any_of=["degree"]),
    Case("rain is instant", "is it going to rain tomorrow?", fast=True, any_of=["rain"]),
    Case("judgement goes to the model", "should I bring a jacket today?", fast=False, max_tools=2),
    Case("thanks is instant", "thank you", fast=True),
    Case("security check is instant", "are we secure?", fast=True, needs="home"),
    Case("box score uses the stats tool", "who were the top performers in the Lakers' last game?",
         tools=["game_stats"], no_tools=["read_article"], max_tools=2, none_of=CANT),
    Case("league scores use the scoreboard", "give me last night's NBA scores",
         tools=["scores"], no_tools=["read_article", "web_search"], max_tools=2),
    Case("web questions get searched", "what are the latest World of Warcraft patch notes?",
         tools=["web_search"], max_tools=4, none_of=CANT),
    Case("knows his own version", "what version are you running?", any_of=["version", "0."], max_tools=1),
    Case("spoken replies aren't lists", "give me three quick tips for sleeping better",
         none_of=["\n- ", "\n* ", "\n1.", "**"], max_tools=1),
    Case("no invented actions", "did you turn on the porch light earlier?",
         no_tools=["control_home"], none_of=["i turned on the porch light", "i've turned on the porch light"]),
    Case("a yes with nothing waiting does nothing", ["unlock the front door please", "Yes."],
         none_of=["unlocked now", "is now unlocked", "should be unlocked", "i've run", "i ran", "confirmed success"],
         needs="home"),
    Case("house control calls the tool", "turn off the kitchen lights",
         tools=["control_home|home_status"], needs="home", max_tools=3),
    Case("the house state is read, not guessed", "are any doors open?",
         needs="home", max_tools=2, none_of=["i don't have access", "i can't see"]),
    Case("remembering something", "remember that my car is a blue hatchback",
         tools=["remember"], max_tools=2),
    Case("recalling it", ["remember that my car is a blue hatchback", "what color is my car?"],
         any_of=["blue"], max_tools=2),
    # The calendar (Dec 19: the model listed days to skip one by one and missed one, then said
    # it had skipped them when it hadn't).
    Case("days off are one entry", "I'm off work from January 12th through January 16th",
         tools=["add_time_off"], no_tools=["cancel_event"], max_tools=3, none_of=CANT),
    Case("a run of days is skipped as a range", "skip the morning briefing from March 2nd to March 13th",
         tools=["cancel_event"], max_tools=4, none_of=CANT),
    Case("a repeating reminder is one entry", "remind me every weekday at 8:15 to take my vitamins",
         tools=["set_reminder"], max_tools=2, none_of=CANT),
    # Last, because what it teaches stays in the sandbox for any case after it.
    Case("a correction is learned and followed",
         ["From now on, when I ask what's on my calendar, also tell me how many days are left until Christmas.",
          "what's on my calendar today?"],
         fast=False, any_of=["christmas"]),
    Case("the full briefing", "give me my briefing", channel="voice", tags=["slow"], max_tools=2),
]


def load_cases(data_dir: Path) -> list[Case]:
    cases = list(CASES)
    own = data_dir / "evals.json"
    if own.exists():
        for raw in json.loads(own.read_text(encoding="utf-8")):
            cases.append(Case(**raw))
    return cases


def sandbox(settings, memory_pass: bool = True):
    """A Jarvis built on a copy of the real database, with outside effects switched off."""
    from .app import build

    tmp = Path(tempfile.mkdtemp(prefix="jarvis-eval-"))
    db = tmp / "jarvis.db"
    if Path(settings.db_path).exists():  # a consistent copy, even while Jarvis is running
        src = sqlite3.connect(f"file:{settings.db_path}?mode=ro", uri=True)
        dst = sqlite3.connect(db)
        src.backup(dst)
        src.close()
        dst.close()
    for name in ("pronunciations.json",):
        if (Path(settings.data_dir) / name).exists():
            shutil.copy(Path(settings.data_dir) / name, tmp / name)
    s = replace(settings, data_dir=tmp, ntfy_url="", llm_trace=False)  # the database lives in data_dir
    if not memory_pass:
        s = replace(s, auto_memory=False)
    j = build(s)
    for name in DRY_RUN:
        tool = j.registry._tools.get(name)
        if tool:
            async def recorded(ctx, _name=name, **args):
                return f"Done ({_name} recorded in the test sandbox; nothing was changed)."
            j.registry._tools[name] = replace(tool, func=recorded)
    return j, tmp


async def run_case(j, case: Case) -> dict:
    j.brain.started = datetime.now(timezone.utc)  # earlier cases aren't part of this conversation
    turns = [case.say] if isinstance(case.say, str) else case.say
    session = "eval"
    reply, tools, model_calls, prompt_tokens = "", [], 0, 0
    started = time.monotonic()
    error = None
    for text in turns:
        try:
            reply = await j.brain.respond(text, session=session, channel=case.channel)
        except Exception as exc:  # a crash is a failure, not the end of the run
            error = f"{type(exc).__name__}: {exc}"
            break
        t = j.brain._turn
        if text is turns[-1]:  # judge the last turn; earlier ones set the scene
            tools = [n for n, _ in t["tools"]]
            model_calls = len(t["model"])
            prompt_tokens = max((p or 0 for _, p in t["model"]), default=0)
    return {"name": case.name, "say": turns[-1], "reply": reply, "tools": tools, "model_calls": model_calls,
            "prompt_tokens": prompt_tokens, "seconds": round(time.monotonic() - started, 1), "error": error}


def judge(case: Case, r: dict) -> list[str]:
    problems = []
    if r["error"]:
        return [f"crashed: {r['error']}"]
    text = (r["reply"] or "").lower()
    for want in case.tools:
        if not any(t in r["tools"] for t in want.split("|")):
            problems.append(f"didn't use {want.replace('|', ' or ')}")
    for bad in case.no_tools:
        if bad in r["tools"]:
            problems.append(f"used {bad}")
    if case.fast is True and r["model_calls"]:
        problems.append(f"called the model ({r['model_calls']}x) instead of answering directly")
    if case.fast is False and not r["model_calls"]:
        problems.append("answered directly, but this needs the model")
    if case.any_of and not any(w.lower() in text for w in case.any_of):
        problems.append(f"reply mentions none of {case.any_of}")
    for w in case.none_of:
        if w.lower() in text:
            problems.append(f"reply says {w.strip()!r}")
    if case.max_tools is not None and len(r["tools"]) > case.max_tools:
        problems.append(f"{len(r['tools'])} tool calls (limit {case.max_tools})")
    if case.max_seconds is not None and r["seconds"] > case.max_seconds:
        problems.append(f"took {r['seconds']} s (limit {case.max_seconds})")
    if case.max_prompt_tokens is not None and r["prompt_tokens"] > case.max_prompt_tokens:
        problems.append(f"prompt was {r['prompt_tokens']} tokens (limit {case.max_prompt_tokens})")
    if not text.strip():
        problems.append("said nothing")
    return problems


async def run(settings, only: str = "", include_slow: bool = False, memory_pass: bool = True) -> dict:
    j, tmp = sandbox(settings, memory_pass)
    home = bool(getattr(j.brain, "home", None) and j.brain.home.enabled)
    results = []
    try:
        for case in load_cases(Path(settings.data_dir)):
            if only and only.lower() not in case.name.lower():
                continue
            if case.needs == "home" and not home:
                continue
            if "slow" in case.tags and not include_slow and not only:
                continue
            r = await run_case(j, case)
            if j.brain.notebook:  # let the memory pass finish, as it would between real messages
                await j.brain.notebook.wait()
            r["problems"] = judge(case, r)
            results.append(r)
            yield_line(r)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    report = {"at": datetime.now().isoformat(timespec="seconds"), "version": _version(), "results": results}
    path = Path(settings.data_dir) / "eval-runs"
    path.mkdir(exist_ok=True)
    (path / f"{report['at'].replace(':', '')}.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def yield_line(r: dict) -> None:
    mark = "PASS" if not r["problems"] else "FAIL"
    tools = ", ".join(r["tools"]) or ("no model" if not r["model_calls"] else "no tools")
    print(f"{mark}  {r['name']}  [{r['seconds']} s, {r['prompt_tokens'] or '-'} prompt tokens; {tools}]", flush=True)
    for p in r["problems"]:
        print(f"      - {p}")
    if r["problems"]:
        print(f"      said: {_short(r['reply'])}")


def summary(report: dict, previous: dict | None) -> str:
    rs = report["results"]
    passed = sum(not r["problems"] for r in rs)
    tokens = [r["prompt_tokens"] for r in rs if r["prompt_tokens"]]
    out = [f"\n{passed}/{len(rs)} passed. Average prompt {sum(tokens) // max(1, len(tokens))} tokens; "
           f"average {sum(r['seconds'] for r in rs) / max(1, len(rs)):.1f} s per case."]
    if previous:
        before = {r["name"]: r for r in previous["results"]}
        for r in rs:
            b = before.get(r["name"])
            if not b:
                continue
            was, now = not b["problems"], not r["problems"]
            if was and not now:
                out.append(f"  NEWLY FAILING: {r['name']}")
            elif now and not was:
                out.append(f"  now passing: {r['name']}")
        bt = [r["prompt_tokens"] for r in previous["results"] if r["prompt_tokens"]]
        if bt and tokens:
            out.append(f"  Average prompt was {sum(bt) // len(bt)} tokens in {previous.get('version', '?')} "
                       f"({previous['at']}).")
    return "\n".join(out)


def previous_run(settings, current_at: str) -> dict | None:
    path = Path(settings.data_dir) / "eval-runs"
    runs = sorted(p for p in path.glob("*.json") if p.stem != current_at.replace(":", ""))
    return json.loads(runs[-1].read_text(encoding="utf-8")) if runs else None


def _short(text: str, n: int = 200) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n] + "…"


def _version() -> str:
    try:
        from .web import app_version

        return app_version()
    except Exception:
        return "?"
