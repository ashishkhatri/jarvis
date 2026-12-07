"""Catches Jarvis's main loop getting stuck, and logs exactly what was running.

Everything live (hands-free audio, the web app, reminders) shares one asyncio loop. If any
code blocks it, audio piles up and 'Hey Jarvis' is heard late. A heartbeat task ticks every
100 ms; a separate thread checks it, and when the loop has been stuck for over a second it
logs the stack of the loop's thread: the line of code responsible.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
import traceback

log = logging.getLogger(__name__)


def start(stall_seconds: float = 1.0) -> None:
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    beat = {"t": time.monotonic()}

    async def heartbeat():
        while True:
            beat["t"] = time.monotonic()
            await asyncio.sleep(0.1)

    loop.create_task(heartbeat())

    def watch():
        reported = 0.0
        while True:
            time.sleep(0.25)
            stuck = time.monotonic() - beat["t"]
            if stuck > stall_seconds and beat["t"] != reported:
                reported = beat["t"]
                frame = sys._current_frames().get(loop_thread)
                where = "".join(traceback.format_stack(frame, limit=12)) if frame else "(no stack)"
                log.warning("Main loop stuck for %.1f s; it was running:\n%s", stuck, where)

    threading.Thread(target=watch, name="loop-watchdog", daemon=True).start()
