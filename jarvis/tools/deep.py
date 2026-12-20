"""think_deeply: hand a hard problem to the model with thinking switched on."""

from __future__ import annotations

import logging

from ..people import address
from . import ToolContext, ToolRegistry

log = logging.getLogger(__name__)

REASONER_PROMPT = (
    "You are the careful reasoning part of Jarvis, a personal assistant. Think the problem "
    "through, then give a clear, concise final answer that Jarvis can relay to the user. "
    "State assumptions briefly. No preamble."
)


def register_deep_tools(registry: ToolRegistry, brain) -> None:
    @registry.register(
        "think_deeply",
        "Work through something that needs real reasoning: planning, comparing options, "
        "multi-step maths or logic, tricky advice. Don't use it for chit-chat or simple facts. "
        "Include all the details the problem needs, since the reasoner can't see the conversation.",
        {
            "type": "object",
            "properties": {
                "problem": {"type": "string", "description": "The full problem, with all relevant details."}
            },
            "required": ["problem"],
        },
    )
    async def think_deeply(ctx: ToolContext, problem: str) -> str:
        notify = ctx.extras.get("notify")
        if notify:
            try:
                await notify(f"One moment, {address(ctx.settings)}. Let me think that through.")
            except Exception:
                log.exception("notify failed")
        s = brain.settings
        resp = await brain.client.chat.completions.create(
            model=s.llm_model,
            messages=[
                {"role": "system", "content": REASONER_PROMPT},
                {"role": "user", "content": problem},
            ],
            max_tokens=s.llm_think_max_tokens,
            temperature=s.llm_temperature,
            timeout=s.llm_think_timeout,
            extra_body={**s.llm_extra_body, **brain.profile.get("think_on", {})} or None,
        )
        from ..brain import clean_reply

        answer = clean_reply(resp.choices[0].message.content)
        return answer or "The reasoning ran out of room before reaching an answer."
