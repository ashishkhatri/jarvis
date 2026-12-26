"""Wiring: build every part of Jarvis from settings, in one place."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field

from .approvals import ApprovalGate
from .brain import Brain
from .config import Settings, load_settings
from .memory import Memory
from .notebook import Notebook
from .tools import ToolContext, ToolRegistry
from .events import register_calendar_tools
from .lists import register_list_tools
from .briefing import Briefing, register_briefing_tools
from .feeds import Sports
from .homeassistant import HomeAssistant, register_home_tools
from .interests import register_interest_tools
from .sources import Reader, register_source_tools
from .monitor import Monitor, register_monitor_tools
from .promises import register_promise_tools
from .trackers import register_tracker_tools
from .meetings import MicPause, register_meeting_tools
from .routines import ensure_briefing, register_routine_tools
from .thinking import load_profile
from .tools.builtin import register_builtin_tools
from .tools.deep import register_deep_tools
from .tools.world import register_world_tools


@dataclass
class Jarvis:
    settings: Settings
    memory: Memory
    registry: ToolRegistry
    gate: ApprovalGate
    brain: Brain
    pause: MicPause = field(default_factory=MicPause)

    def context(self, session: str = "default", channel: str = "text") -> ToolContext:
        extras = {"notebook": self.brain.notebook} if self.brain.notebook else {}
        return ToolContext(memory=self.memory, settings=self.settings, session=session, channel=channel,
                           extras=extras)


def make_llm_client(settings: Settings):
    from openai import AsyncOpenAI

    return AsyncOpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key, timeout=settings.llm_timeout)


def apply_quiet_hours(memory, settings) -> None:
    import json

    raw = memory.get("quiet_hours")
    if raw:
        q = json.loads(raw)
        settings.quiet_start, settings.quiet_end = q["start"], q["end"]


def build(settings: Settings | None = None, client=None) -> Jarvis:
    settings = settings or load_settings()
    memory = Memory(settings.db_path, tz=settings.timezone)
    memory.tidy_facts()
    apply_quiet_hours(memory, settings)   # set by talking or in the app: wins over .env
    ensure_briefing(memory, settings)
    registry = ToolRegistry()
    register_builtin_tools(registry)
    register_world_tools(registry)
    from .mail import register_mail_tools
    register_mail_tools(registry, settings)
    register_routine_tools(registry)
    register_calendar_tools(registry, memory)
    pause = MicPause(ignore=tuple(x.strip() for x in settings.mic_pause_ignore.split(",")),
                     enabled=settings.mic_pause)
    if sys.platform == "win32":  # opening Zoom needs the PC; on the server this comes back with the PC helper
        register_meeting_tools(registry, memory, pause)
    register_tracker_tools(registry, memory)
    register_list_tools(registry, memory)
    register_promise_tools(registry, memory)
    monitor = Monitor(settings, memory)
    register_monitor_tools(registry, monitor)
    home = HomeAssistant(settings, memory)
    register_home_tools(registry, home)
    reader = Reader()
    register_source_tools(registry, memory, reader)
    register_interest_tools(registry, memory)
    from .lessons import register_lesson_tools

    register_lesson_tools(registry, memory)
    from .websearch import register_search_tools

    register_search_tools(registry, settings)
    from .gamestats import register_gamestats_tools

    register_gamestats_tools(registry, settings)
    from .pantry import Pantry, register_pantry_tools
    from .budget import Budget, register_budget_tools

    pantry = Pantry(settings, memory)
    register_pantry_tools(registry, pantry)
    budget = Budget(settings, memory)
    register_budget_tools(registry, budget)
    from .maps import Maps, register_maps_tools

    maps = Maps(settings, memory)
    register_maps_tools(registry, maps)
    briefing = Briefing(settings, memory, reader, Sports())
    register_briefing_tools(registry, briefing)
    gate = ApprovalGate(memory, registry)
    client = client or make_llm_client(settings)
    brain = Brain(settings, memory, registry, gate, client)
    brain.monitor = monitor
    brain.home = home
    brain.briefing = briefing
    brain.pantry = pantry
    brain.budget = budget
    brain.maps = maps
    from .doorbell import Doorbell, register_doorbell_tools

    brain.doorbell = Doorbell(settings, home, brain)
    register_doorbell_tools(registry, brain.doorbell)
    briefing.brain = brain
    brain.profile = load_profile(settings)
    brain.notebook = Notebook(settings, memory, client)
    from .voices import make_voices, register_voice_tools

    brain.voices = make_voices(memory, settings)
    register_voice_tools(registry, brain)
    brain.notebook.home = home
    brain.notebook.think_off = brain.profile.get("think_off", {})
    register_deep_tools(registry, brain)
    return Jarvis(settings, memory, registry, gate, brain, pause)
