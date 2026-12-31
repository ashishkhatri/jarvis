"""Settings, read from environment variables (and a .env file if present)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


@dataclass
class Settings:
    llm_base_url: str = "http://localhost:1234/v1"
    llm_api_key: str = "lm-studio"
    llm_model: str = "qwen3.6-35b-a3b"
    llm_temperature: float = 0.6
    llm_extra_body: dict = field(default_factory=dict)
    llm_max_tokens: int = 600        # caps runaway "thinking"
    llm_timeout: float = 60.0        # seconds before giving up on the model
    llm_think_max_tokens: int = 6000 # budget for think_deeply
    llm_think_timeout: float = 240.0

    timezone: str = "America/Chicago"
    data_dir: Path = Path("./data")
    persona_path: Path = Path("./persona.md")
    user_name: str = "sir"

    host: str = "0.0.0.0"
    port: int = 8000

    # Voice
    stt_model: str = "small.en"        # faster-whisper model
    stt_device: str = "cpu"            # cpu | cuda
    stt_compute: str = "int8"          # int8 on CPU, float16 on GPU
    tts_engine: str = "kokoro"          # kokoro (natural) | piper (lighter)
    tts_voice: str = "bm_george"        # Kokoro: bm_george, bm_lewis, bm_daniel, bm_fable
    tts_speed: float = 1.1
    wake_model: str = "hey_jarvis"
    wake_threshold: float = 0.5
    followup_seconds: float = 20.0
    mic_pause: bool = True                             # go quiet while another app uses the mic
    mic_pause_ignore: str = ""                         # comma-separated app names that don't count
    discord_client_id: str = ""                        # stay awake while muted in Discord
    discord_client_secret: str = ""
    web_password: str = ""                             # the phone app is off until this is set
    web_public_url: str = ""                           # e.g. https://jarvis.example.com
    watch: bool = True                  # announce weather alerts and breaking news as they happen (watch.py)
    email_user: str = ""                # read your email for things to remember (mail.py); read-only
    email_password: str = ""            # Gmail: an app password, not your Google password
    email_imap_host: str = "imap.gmail.com"
    email_folder: str = "INBOX"
    satellites: str = ""                # room units: "office@192.168.1.50, bedroom@192.168.1.51"
    satellite_key: str = ""             # their ESPHome API encryption key (api_key in its secrets)
    voice_match: float = 0.5   # how alike a voice must be to one Jarvis knows (0-1) to count as theirs
    satellite_wake_word: str = "jarvis"   # which of the unit's wake words: part of its name, e.g. "jarvis", "nabu"
    satellite_wake_sensitivity: str = ""  # "slightly", "moderately" or "very" sensitive; empty: leave it
    speech_pause: float = 1.6           # seconds of quiet that end what you're saying (rooms, units, phone)
    satellite_listen_after_interrupt: bool = True    # "Hey Jarvis" during an answer: listen again (not just stop)
    satellite_follow_up: bool = True    # keep listening after every answer
    satellite_dsp_route: str = ""       # which processed mic audio goes where on the unit, e.g. "asr to stt"
    satellite_end_sound: bool = True    # a falling chime when a conversation ends without an answer
    satellite_glow: bool = True         # dim blue LED ring while a unit hears someone talking
    satellite_volume: int = 90          # speaker volume Jarvis sets on each unit when it connects (0-100; -1: leave it)
    satellite_audio_base: str = ""      # where room units fetch his voice; default: this server's LAN address
    ntfy_url: str = ""                                 # push notifications (self-hosted ntfy)
    ntfy_topic: str = ""
    ntfy_token: str = ""
    ntfy_voice: bool = True                            # attach George's voice to push notifications
    barge_in: bool = True                              # say "Hey Jarvis" while he talks to cut in
    audio_input: str | int | None = None   # sounddevice device name or index; None = default
    audio_output: str | int | None = None

    # Proactive behaviour
    event_alert_minutes: int = 10                      # spoken heads-up before timed events (0 = off)
    briefing_time: str = "07:30"                       # local time, HH:MM
    briefing_days: str = "mon,tue,wed,thu,fri"         # or "daily", or "" to turn off
    quiet_start: str = "22:00"                         # Jarvis's own initiatives wait until
    quiet_end: str = "07:00"                           # quiet hours end (your reminders don't)

    # How many recent messages (user + assistant) go into each prompt.
    history_messages: int = 12
    auto_memory: bool = False          # save notes after each exchange (on by default via .env loading)
    embed_model: str = ""              # LM Studio embedding model id; empty = keyword search only
    embed_min_similarity: float = 0.55
    pve_url: str = ""                  # Proxmox API, e.g. https://192.168.1.10:8006
    pve_token: str = ""                # read-only API token: user@realm!tokenid=secret
    pve_verify_tls: bool = False       # Proxmox uses a self-signed certificate by default
    watch_urls: str = ""               # web services to check: "Immich=http://..., Vaultwarden=https://..."
    monitor_minutes: int = 5
    briefing_feeds: bool = False       # fetch news, weather, sports etc. for the briefing (on via .env loading)
    briefing_max_tokens: int = 3000    # a full briefing is long
    ha_url: str = ""                   # Home Assistant, e.g. http://192.168.1.30:8123
    llm_trace: bool = False            # record every model call to <data>/llm-trace.jsonl (on via .env loading)
    searxng_url: str = ""              # your own SearXNG, e.g. http://192.168.1.40:8080 (web search)
    ha_token: str = ""                 # a long-lived access token from your HA profile
    pantry_url: str = ""               # the Pantry app, e.g. http://192.168.1.60:8790 (pantry.py)
    pantry_key: str = ""               # Pantry: Settings > API keys
    budget_url: str = ""               # the Budget app, e.g. http://192.168.1.61:8765 (budget.py)
    budget_key: str = ""               # Budget: Settings > Sign-in & API keys
    maps_routing_url: str = ""         # Jarvis Maps' Valhalla, e.g. http://192.168.1.70:8002 (maps.py)
    maps_address_url: str = ""         # Jarvis Maps' Nominatim, e.g. http://192.168.1.70:8088
    outside_checks: str = ""           # checks the phone runs over cellular, relayed to Uptime Kuma (outside.py)
    doorbell_camera: str = ""          # HA camera entity or a snapshot URL (doorbell.py)
    doorbell_ring: str = ""            # HA entities that fire on a ring, comma-separated
    doorbell_motion: str = ""          # HA entities that fire on motion/person, comma-separated
    doorbell_cooldown: float = 120     # seconds before motion is mentioned again
    doorbell_vision_model: str = ""    # a model that can see images, if the main one can't
    maps_traffic_url: str = ""         # Jarvis Maps' live traffic; defaults to the routing host, port 8003
    leave_by_heads_up: int = 10        # minutes before you need to leave for an event with an address
    leave_by_buffer: int = 5           # minutes added to the drive, to park and walk in
    # Safety stop for tool-calling loops.
    max_tool_rounds: int = 5

    @property
    def db_path(self) -> Path:
        return self.data_dir / "jarvis.db"


def _device(value: str | None) -> str | int | None:
    """Audio device from .env: blank = system default, a number = index, else a name."""
    if value is None or not value.strip():
        return None
    value = value.strip()
    return int(value) if value.isdigit() else value


def load_settings(env_file: str | None = None) -> Settings:
    load_dotenv(env_file or ".env")
    env = os.environ

    extra_raw = env.get("LLM_EXTRA_BODY", "").strip()
    try:
        extra = json.loads(extra_raw) if extra_raw else {}
    except json.JSONDecodeError as exc:
        raise SystemExit(f"LLM_EXTRA_BODY is not valid JSON: {exc}") from exc

    s = Settings(
        llm_base_url=env.get("LLM_BASE_URL", Settings.llm_base_url),
        llm_api_key=env.get("LLM_API_KEY", Settings.llm_api_key),
        llm_model=env.get("LLM_MODEL", Settings.llm_model),
        llm_temperature=float(env.get("LLM_TEMPERATURE", Settings.llm_temperature)),
        auto_memory=env.get("AUTO_MEMORY", "1").lower() not in ("0", "false", "no", "off"),
        briefing_feeds=env.get("BRIEFING_FEEDS", "1").lower() not in ("0", "false", "no", "off"),
        pve_url=env.get("PVE_URL", ""),
        pve_token=env.get("PVE_TOKEN", ""),
        pve_verify_tls=env.get("PVE_VERIFY_TLS", "0").lower() in ("1", "true", "yes", "on"),
        watch_urls=env.get("WATCH_URLS", ""),
        monitor_minutes=int(env.get("MONITOR_MINUTES", "5")),
        ha_url=env.get("HA_URL", ""),
        searxng_url=env.get("SEARXNG_URL", "").rstrip("/"),
        llm_trace=env.get("LLM_TRACE", "1").lower() not in ("0", "false", "no", "off", ""),
        ha_token=env.get("HA_TOKEN", ""),
        pantry_url=env.get("PANTRY_URL", "").strip().rstrip("/"),
        pantry_key=env.get("PANTRY_KEY", "").strip(),
        budget_url=env.get("BUDGET_URL", "").strip().rstrip("/"),
        budget_key=env.get("BUDGET_KEY", "").strip(),
        maps_routing_url=env.get("MAPS_ROUTING_URL", "").strip().rstrip("/"),
        maps_address_url=env.get("MAPS_ADDRESS_URL", "").strip().rstrip("/"),
        maps_traffic_url=env.get("MAPS_TRAFFIC_URL", "").strip().rstrip("/"),
        outside_checks=env.get("OUTSIDE_CHECKS", "").strip(),
        doorbell_camera=env.get("DOORBELL_CAMERA", "").strip(),
        doorbell_ring=env.get("DOORBELL_RING", "").strip(),
        doorbell_motion=env.get("DOORBELL_MOTION", "").strip(),
        doorbell_cooldown=float(env.get("DOORBELL_COOLDOWN", "") or 120),
        doorbell_vision_model=env.get("DOORBELL_VISION_MODEL", "").strip(),
        leave_by_heads_up=int(env.get("LEAVE_BY_HEADS_UP", "10") or 10),
        leave_by_buffer=int(env.get("LEAVE_BY_BUFFER", "5") or 5),
        embed_model=env.get("EMBED_MODEL", ""),
        embed_min_similarity=float(env.get("EMBED_MIN_SIMILARITY", "0.55")),
        llm_extra_body=extra,
        llm_max_tokens=int(env.get("LLM_MAX_TOKENS", Settings.llm_max_tokens)),
        llm_timeout=float(env.get("LLM_TIMEOUT", Settings.llm_timeout)),
        llm_think_max_tokens=int(env.get("LLM_THINK_MAX_TOKENS", Settings.llm_think_max_tokens)),
        llm_think_timeout=float(env.get("LLM_THINK_TIMEOUT", Settings.llm_think_timeout)),
        timezone=env.get("JARVIS_TIMEZONE", Settings.timezone),
        data_dir=Path(env.get("JARVIS_DATA_DIR", "./data")),
        persona_path=Path(env.get("JARVIS_PERSONA", "./persona.md")),
        user_name=env.get("JARVIS_USER_NAME", Settings.user_name),
        host=env.get("JARVIS_HOST", Settings.host),
        port=int(env.get("JARVIS_PORT", Settings.port)),
        stt_model=env.get("STT_MODEL", Settings.stt_model),
        stt_device=env.get("STT_DEVICE", Settings.stt_device),
        stt_compute=env.get("STT_COMPUTE", Settings.stt_compute),
        tts_engine=env.get("TTS_ENGINE", Settings.tts_engine).strip().lower(),
        tts_voice=env.get("TTS_VOICE", Settings.tts_voice),
        tts_speed=float(env.get("TTS_SPEED", Settings.tts_speed)),
        wake_model=env.get("WAKE_MODEL", Settings.wake_model),
        wake_threshold=float(env.get("WAKE_THRESHOLD", Settings.wake_threshold)),
        followup_seconds=float(env.get("FOLLOWUP_SECONDS", Settings.followup_seconds)),
        mic_pause=env.get("MIC_PAUSE", "true").strip().lower() in ("1", "true", "yes", "on"),
        mic_pause_ignore=env.get("MIC_PAUSE_IGNORE", ""),
        discord_client_id=env.get("DISCORD_CLIENT_ID", "").strip(),
        discord_client_secret=env.get("DISCORD_CLIENT_SECRET", "").strip(),
        web_password=env.get("WEB_PASSWORD", ""),
        web_public_url=env.get("WEB_PUBLIC_URL", "").strip().rstrip("/"),
        watch=env.get("WATCH", "1").strip().lower() not in ("0", "false", "no", "off"),
        email_user=env.get("EMAIL_USER", "").strip(),
        email_password=env.get("EMAIL_PASSWORD", "").replace(" ", "").strip(),
        email_imap_host=env.get("EMAIL_IMAP_HOST", Settings.email_imap_host).strip(),
        email_folder=env.get("EMAIL_FOLDER", Settings.email_folder).strip(),
        satellites=env.get("SATELLITES", "").strip(),
        satellite_key=env.get("SATELLITE_KEY", "").strip(),
        satellite_volume=int(env.get("SATELLITE_VOLUME", "90").strip() or 90),
        voice_match=float(env.get("VOICE_MATCH", "0.5") or 0.5),
        satellite_wake_word=env.get("SATELLITE_WAKE_WORD", "").strip() or "jarvis",
        satellite_wake_sensitivity=env.get("SATELLITE_WAKE_SENSITIVITY", "").strip().lower(),
        speech_pause=float(env.get("SPEECH_PAUSE", "1.6").strip() or 1.6),
        satellite_listen_after_interrupt=env.get("SATELLITE_LISTEN_AFTER_INTERRUPT", "1").strip().lower() not in ("0", "false", "no", "off"),
        satellite_follow_up=env.get("SATELLITE_FOLLOW_UP", "1").strip().lower() not in ("0", "false", "no", "off"),
        satellite_dsp_route=env.get("SATELLITE_DSP_ROUTE", "").strip().lower(),
        satellite_end_sound=env.get("SATELLITE_END_SOUND", "1").strip().lower() not in ("0", "false", "no", "off"),
        satellite_glow=env.get("SATELLITE_GLOW", "1").strip().lower() not in ("0", "false", "no", "off"),
        satellite_audio_base=env.get("SATELLITE_AUDIO_BASE", "").strip().rstrip("/"),
        ntfy_url=env.get("NTFY_URL", "").strip(),
        ntfy_topic=env.get("NTFY_TOPIC", "").strip(),
        ntfy_token=env.get("NTFY_TOKEN", "").strip(),
        ntfy_voice=env.get("NTFY_VOICE", "true").strip().lower() in ("1", "true", "yes", "on"),
        barge_in=env.get("BARGE_IN", "true").strip().lower() in ("1", "true", "yes", "on"),
        event_alert_minutes=int(env.get("EVENT_ALERT_MINUTES", Settings.event_alert_minutes)),
        briefing_time=env.get("BRIEFING_TIME", Settings.briefing_time),
        briefing_days=env.get("BRIEFING_DAYS", Settings.briefing_days),
        quiet_start=env.get("QUIET_START", Settings.quiet_start),
        quiet_end=env.get("QUIET_END", Settings.quiet_end),
        audio_input=_device(env.get("AUDIO_INPUT")),
        audio_output=_device(env.get("AUDIO_OUTPUT")),
    )
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s
