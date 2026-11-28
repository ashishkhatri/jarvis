"""Per-request control of the model's hidden "thinking".

Servers differ in which request field turns thinking off, so `jarvis check` probes the
known switches against the loaded model, keeps the first that works, and saves it to
data/model_profile.json. The Brain then sends "think off" on normal turns and "think on"
only for the think_deeply tool and background work.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from .brain import clean_reply

log = logging.getLogger(__name__)

# Tried in order. Each pair is (think_off, think_on) request fields.
CANDIDATES: list[tuple[str, dict, dict]] = [
    ("reasoning_effort", {"reasoning_effort": "none"}, {"reasoning_effort": "high"}),
    ("reasoning.effort", {"reasoning": {"effort": "none"}}, {"reasoning": {"effort": "high"}}),
    ("chat_template_kwargs", {"chat_template_kwargs": {"enable_thinking": False}},
     {"chat_template_kwargs": {"enable_thinking": True}}),
    ("enable_thinking", {"enable_thinking": False}, {"enable_thinking": True}),
]

# A small question models tend to reason about, so "thinking" shows up if it's on.
PROBE_PROMPT = [
    {"role": "system", "content": "You are Jarvis, a helpful assistant."},
    {"role": "user", "content": "A train leaves at 3:40pm and the trip takes 2 hours 35 minutes. "
                                "What time does it arrive? Answer in one short sentence."},
]


def profile_path(settings) -> Path:
    return settings.data_dir / "model_profile.json"


def load_profile(settings) -> dict:
    try:
        data = json.loads(profile_path(settings).read_text(encoding="utf-8"))
        if data.get("model") == settings.llm_model:
            return data
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {"model": settings.llm_model, "think_off": {}, "think_on": {}, "method": "unknown"}


def save_profile(settings, profile: dict) -> None:
    profile_path(settings).write_text(json.dumps(profile, indent=2), encoding="utf-8")


def _thought(msg) -> bool:
    """Did this reply include hidden thinking?"""
    if getattr(msg, "reasoning_content", None):
        return True
    extra = getattr(msg, "model_extra", None) or {}
    if extra.get("reasoning_content") or extra.get("reasoning"):
        return True
    return "<think>" in (msg.content or "").lower()


async def _ask(client, model: str, extra: dict) -> tuple[bool, float, str]:
    start = time.monotonic()
    resp = await client.chat.completions.create(
        model=model, messages=PROBE_PROMPT, max_tokens=1500, temperature=0, extra_body=extra or None
    )
    msg = resp.choices[0].message
    return _thought(msg), time.monotonic() - start, clean_reply(msg.content)


async def probe(client, settings, report=print) -> dict:
    model = settings.llm_model
    thinks, secs, _ = await _ask(client, model, {})
    report(f"   Plain request: {'thinks' if thinks else 'no thinking'} ({secs:.1f} s)")
    profile = {"model": model, "think_off": {}, "think_on": {}, "method": "none needed"}
    if not thinks:
        # Off by default: find the switch that turns it ON (for think_deeply).
        report("   Off by default. Looking for the switch that turns thinking on ...")
        for name, off, on in CANDIDATES:
            try:
                on_thinks, secs, text = await _ask(client, model, on)
            except Exception as exc:
                report(f"   {name}: rejected ({str(exc)[:80]})")
                continue
            report(f"   {name}: {'thinking ON' if on_thinks else 'no effect'} ({secs:.1f} s) -> {text!r}")
            if on_thinks:
                profile.update(think_off=off, think_on=on, method=name)
                return profile
        profile["method"] = "off by default; no on-switch found"
        report("   Couldn't find a way to turn thinking on. think_deeply will still work, without hidden thinking.")
        return profile

    for name, off, on in CANDIDATES:
        try:
            thinks, secs, text = await _ask(client, model, off)
        except Exception as exc:  # server rejected this field
            report(f"   {name}: rejected ({str(exc)[:80]})")
            continue
        report(f"   {name}: {'still thinks' if thinks else 'thinking OFF'} ({secs:.1f} s) -> {text!r}")
        if not thinks:
            profile.update(think_off=off, think_on=on, method=name)
            return profile

    profile["method"] = "not found"
    report("   None of the known switches turned thinking off for this model.")
    return profile
