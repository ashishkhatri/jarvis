"""A record of every model call: what Jarvis sent and what came back.

Written to <data>/llm-trace.jsonl (one line per call, the newest last), capped at about 20 MB
with one older file kept. 'jarvis trace' prints it readably. The system prompt is the same
on every call, so only its size is kept; everything else is kept in full.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

log = logging.getLogger(__name__)
MAX_BYTES = 20_000_000


def _plain(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    return str(obj)


def record(path: Path, session: str, round_no: int, messages: list, tools: list | None, resp, secs: float,
           keep_system: bool = False, max_tokens: int | None = None) -> None:
    try:
        msgs = [m if isinstance(m, dict) else _plain(m) for m in messages]
        system = msgs[0] if msgs and msgs[0].get("role") == "system" and not keep_system else None
        msg = resp.choices[0].message
        usage = getattr(resp, "usage", None)
        entry = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"), "session": session, "call": round_no, "seconds": round(secs, 2),
            "system_chars": len(str(system.get("content", ""))) if system else 0,
            "tools_offered": [t.get("function", {}).get("name") for t in tools or []],
            "messages": msgs[1:] if system else msgs,
            "reply": {"content": msg.content, "tool_calls": [_plain(c) for c in (msg.tool_calls or [])],
                      "finish_reason": getattr(resp.choices[0], "finish_reason", None)},
            "usage": _plain(usage) if usage else None,
            "max_tokens": max_tokens,
        }
        if path.exists() and path.stat().st_size > MAX_BYTES:
            path.replace(path.with_suffix(".jsonl.1"))
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=_plain, ensure_ascii=False) + "\n")
    except Exception:  # a trace must never break a reply
        log.debug("Couldn't write the model trace", exc_info=True)


def _content(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, list):  # content parts
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return c or ""


def show(path: Path, last: int = 5, full: bool = False, width: int = 600) -> str:
    if not path.exists():
        return f"No trace yet ({path}). It fills in as Jarvis calls the model."
    lines = path.read_text(encoding="utf-8").splitlines()[-last:]
    def cut(s: str) -> str:  # keep both ends: the user's words come after the long <context> block
        if full or len(s) <= width:
            return s
        half = width // 2
        return f"{s[:half]} … [{len(s) - width} chars skipped] … {s[-half:]}"
    out = []
    for raw in lines:
        e = json.loads(raw)
        u = e.get("usage") or {}
        out.append(f"===== {e['at']}  [{e['session']}]  call {e['call']}  {e['seconds']} s  "
                   f"{u.get('prompt_tokens', '?')} in / {u.get('completion_tokens', '?')} out  "
                   f"(system prompt {e['system_chars']} chars, {len(e['tools_offered'])} tools offered)")
        msgs = e["messages"] if full else e["messages"][-6:]  # the turn so far; --full for the whole history
        if not full and len(e["messages"]) > 6:
            out.append(f"  ({len(e['messages']) - 6} earlier messages; --full shows them)")
        for m in msgs:
            role = m.get("role", "?")
            if role == "tool":
                out.append(f"  TOOL RESULT: {cut(_content(m))}")
            elif role == "assistant" and m.get("tool_calls"):
                for c in m["tool_calls"]:
                    fn = c.get("function", {})
                    out.append(f"  ASSISTANT CALLED: {fn.get('name')}({fn.get('arguments')})")
                if _content(m):
                    out.append(f"  ASSISTANT: {cut(_content(m))}")
            else:
                out.append(f"  {role.upper()}: {cut(_content(m))}")
        r = e["reply"]
        for c in r.get("tool_calls") or []:
            fn = c.get("function", {})
            out.append(f"  --> MODEL CALLS: {fn.get('name')}({fn.get('arguments')})")
        if r.get("content"):
            out.append(f"  --> MODEL SAYS: {cut(r['content'])}")
        limit = f", reply limit {e['max_tokens']} tokens" if e.get("max_tokens") else ""
        out.append(f"  (finish: {r.get('finish_reason')}{limit})")
    return "\n".join(out)
