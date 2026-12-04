"""Watching the home servers: the Proxmox host(s) through their API, plus any web services.

Every few minutes Jarvis checks:
- ZFS pools are healthy and disks pass their SMART checks
- storage isn't nearly full
- containers and VMs that were running haven't stopped
- last night's backups didn't fail
- the web services you list (WATCH_URLS) still answer
- the Proxmox API itself is reachable

He speaks up only when something changes: a new problem (critical ones straight away,
others held for the morning briefing during quiet hours) and when it's fixed. He can also
answer "how's the server?" or "did the backup work?" any time.

Setup (.env): PVE_URL=https://192.168.1.10:8006, PVE_TOKEN=jarvis@pve!monitor=<secret>
(a read-only API token), optionally WATCH_URLS="Immich=http://192.168.1.20:2283, ...".
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .http import HttpError, check_url, get_json
from .tools import ToolContext

log = logging.getLogger(__name__)

STATE_KEY = "monitor_state"
STORAGE_WARN, STORAGE_CRIT = 0.90, 0.97


def _gb(n: float) -> str:
    return f"{n / 1e12:.1f} TB" if n >= 1e12 else f"{n / 1e9:.0f} GB"


def watch_list(raw: str) -> list[tuple[str, str]]:
    """'Immich=http://x, http://y' -> [('Immich', 'http://x'), ('y', 'http://y')]."""
    out = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        name, _, url = part.partition("=") if "=" in part and not part.startswith("http") else ("", "", part)
        url = url.strip()
        out.append((name.strip() or url.split("//")[-1].split("/")[0], url))
    return out


class Monitor:
    def __init__(self, settings, memory):
        self.settings = settings
        self.memory = memory
        self.last_snapshot: dict | None = None
        self.last_checked: datetime | None = None
        self._api_failures = 0
        self._url_failures: dict[str, int] = {}

    @property
    def enabled(self) -> bool:
        return bool((self.settings.pve_url and self.settings.pve_token) or self.settings.watch_urls)

    # --- reading Proxmox -------------------------------------------------------
    async def _pve(self, path: str):
        url = self.settings.pve_url.rstrip("/") + "/api2/json" + path
        data = await get_json(url, {"Authorization": f"PVEAPIToken={self.settings.pve_token}"},
                              verify=self.settings.pve_verify_tls)
        return (data or {}).get("data")

    async def snapshot(self) -> dict:
        """Everything worth knowing right now. Parts that fail are recorded, not fatal."""
        snap: dict = {"nodes": [], "services": [], "error": None,
                      "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        if self.settings.pve_url and self.settings.pve_token:
            try:
                for n in await self._pve("/nodes") or []:
                    snap["nodes"].append(await self._node(n))
                self._api_failures = 0
            except HttpError as exc:
                self._api_failures += 1
                snap["error"] = str(exc)
        for name, url in watch_list(self.settings.watch_urls):
            up, detail = await check_url(url)
            snap["services"].append({"name": name, "url": url, "up": up, "detail": detail})
        self.last_snapshot, self.last_checked = snap, datetime.now(timezone.utc)
        return snap

    async def _node(self, n: dict) -> dict:
        name = n["node"]
        node = {"name": name, "online": n.get("status") == "online", "cpu": n.get("cpu", 0),
                "mem": (n.get("mem", 0), n.get("maxmem", 1)), "uptime": n.get("uptime", 0),
                "pools": [], "disks": [], "storage": [], "guests": [], "backups": []}
        if not node["online"]:
            return node

        async def part(path, default=None):
            try:
                return await self._pve(path)
            except HttpError as exc:
                log.info("Monitor: %s failed: %s", path, exc)
                node["partial"] = True
                return default

        for p in await part(f"/nodes/{name}/disks/zfs", []) or []:
            node["pools"].append({"name": p.get("name"), "health": p.get("health", "?"),
                                  "used": p.get("alloc", 0), "size": p.get("size", 0)})
        for d in await part(f"/nodes/{name}/disks/list", []) or []:
            node["disks"].append({"dev": d.get("devpath"), "model": d.get("model", ""),
                                  "health": d.get("health", "UNKNOWN"), "wearout": d.get("wearout")})
        for s in await part(f"/nodes/{name}/storage", []) or []:
            if s.get("active") and s.get("total"):
                node["storage"].append({"name": s["storage"], "used": s.get("used", 0), "total": s["total"]})
        for kind in ("lxc", "qemu"):
            for g in await part(f"/nodes/{name}/{kind}", []) or []:
                node["guests"].append({"id": int(g["vmid"]), "name": g.get("name", str(g["vmid"])), "kind": kind,
                                       "status": g.get("status"), "template": bool(g.get("template"))})
        since = int(time.time()) - 26 * 3600
        for t in await part(f"/nodes/{name}/tasks?typefilter=vzdump&since={since}&limit=50", []) or []:
            if t.get("endtime"):
                node["backups"].append({"id": t.get("id", ""), "ok": t.get("status") == "OK",
                                        "status": t.get("status"), "end": t["endtime"]})
        return node

    # --- deciding what's wrong ----------------------------------------------------
    def problems(self, snap: dict, previous: dict) -> dict[str, dict]:
        """key -> {severity, text} for everything wrong now."""
        out: dict[str, dict] = {}

        def add(key, severity, text, fixed=""):
            out[key] = {"severity": severity, "text": text, "fixed": fixed}

        if snap.get("error") and self._api_failures >= 3:
            add("pve-api", "critical", f"I can't reach the Proxmox server ({snap['error']}).",
                "I can reach the Proxmox server again.")
        was_running = set(previous.get("running", []))
        already = previous.get("problems", {})
        for n in snap["nodes"]:
            if not n["online"]:
                add(f"node:{n['name']}", "critical", f"Proxmox node {n['name']} is offline.",
                    f"Proxmox node {n['name']} is back online.")
                continue
            for p in n["pools"]:
                if p["health"] not in ("ONLINE", "?"):
                    add(f"pool:{p['name']}", "critical", f"The {p['name']} ZFS pool is {p['health']}.",
                        f"The {p['name']} ZFS pool is healthy again.")
            for d in n["disks"]:
                if d["health"] not in ("PASSED", "OK", "UNKNOWN", None, ""):
                    add(f"disk:{d['dev']}", "critical",
                        f"Disk {d['dev']} ({d['model'].strip()}) failed its health check ({d['health']}).",
                        f"Disk {d['dev']} passes its health check again.")
            for s in n["storage"]:
                frac = s["used"] / s["total"]
                if frac >= STORAGE_WARN:
                    add(f"storage:{s['name']}", "critical" if frac >= STORAGE_CRIT else "warning",
                        f"Storage {s['name']} is {frac:.0%} full ({_gb(s['total'] - s['used'])} left).",
                        f"Storage {s['name']} has room again.")
            for g in n["guests"]:
                key = f"{n['name']}/{g['id']}"
                # stopped since the last check, or still stopped since we first noticed
                if (key in was_running or f"guest:{key}" in already) and g["status"] != "running" \
                        and not g["template"]:
                    add(f"guest:{key}", "warning", f"{g['name']} ({g['kind'].upper()} {g['id']}) has stopped.",
                        f"{g['name']} is running again.")
            for b in n["backups"]:
                if not b["ok"]:
                    add(f"backup:{b['id'] or n['name']}", "warning",
                        f"A backup on {n['name']} failed ({b['status']}).")
        # A check that couldn't see everything mustn't make earlier problems look fixed.
        if snap.get("error") or any(n.get("partial") for n in snap["nodes"]):
            for key, p in already.items():
                if not key.startswith(("url:", "pve-api")) and key not in out:
                    out[key] = p
        for svc in snap["services"]:
            count = self._url_failures.get(svc["url"], 0) + 1 if not svc["up"] else 0
            self._url_failures[svc["url"]] = count
            if count >= 2:  # two checks in a row, so a blip doesn't count
                add(f"url:{svc['url']}", "warning", f"{svc['name']} isn't answering ({svc['detail']}).",
                    f"{svc['name']} is answering again.")
        return out

    async def check(self) -> tuple[list[dict], list[dict]]:
        """Run the checks. Returns (new problems, problems now fixed)."""
        state = json.loads(self.memory.get(STATE_KEY) or "{}")
        snap = await self.snapshot()
        now = self.problems(snap, state)
        before = state.get("problems", {})
        new = [{"key": k, **v} for k, v in now.items() if k not in before]
        fixed = [{"key": k, **v} for k, v in before.items() if k not in now]
        running = [f"{n['name']}/{g['id']}" for n in snap["nodes"] for g in n["guests"] if g["status"] == "running"]
        if snap.get("error") and state.get("running"):
            running = state["running"]  # API down: don't forget what was running
        self.memory.put(STATE_KEY, json.dumps({"problems": now, "running": running, "at": snap["at"]}))
        return new, fixed

    def current_problems(self) -> list[dict]:
        state = json.loads(self.memory.get(STATE_KEY) or "{}")
        return list(state.get("problems", {}).values())

    # --- words -------------------------------------------------------------------
    def context_line(self, tz: ZoneInfo) -> str | None:
        """One or two lines for Jarvis's context, or None if monitoring isn't set up."""
        if not self.enabled:
            return None
        state = json.loads(self.memory.get(STATE_KEY) or "{}")
        if not state:
            return "Servers: not checked yet."
        at = datetime.fromisoformat(state["at"]).astimezone(tz).strftime("%I:%M %p").lstrip("0")
        probs = list(state.get("problems", {}).values())
        if not probs:
            return f"Servers: all healthy (checked {at}; server_status for details)."
        return f"Servers (checked {at}): " + " ".join(p["text"] for p in probs)

    def report(self, snap: dict, tz: ZoneInfo, focus: str = "") -> str:
        """A full status report for the server_status tool."""
        lines = []
        if snap.get("error"):
            lines.append(f"Proxmox API error: {snap['error']}")
        for n in snap["nodes"]:
            if not n["online"]:
                lines.append(f"Node {n['name']}: OFFLINE")
                continue
            used, total = n["mem"]
            lines.append(f"Node {n['name']}: up {n['uptime'] // 86400} days, CPU {n['cpu']:.0%}, "
                         f"memory {used / total:.0%} of {_gb(total)}")
            for p in n["pools"]:
                lines.append(f"  ZFS pool {p['name']}: {p['health']}, {p['used'] / max(p['size'], 1):.0%} used "
                             f"of {_gb(p['size'])}")
            bad = [d for d in n["disks"] if d["health"] not in ("PASSED", "OK")]
            lines.append(f"  Disks: {len(n['disks'])}, " + (", ".join(f"{d['dev']} {d['health']}" for d in bad)
                                                          if bad else "all passing health checks"))
            worn = [d for d in n["disks"] if isinstance(d.get("wearout"), (int, float)) and d["wearout"] < 20]
            if worn:
                lines.append("  SSD wear: " + ", ".join(f"{d['dev']} {d['wearout']}% life left" for d in worn))
            for s in n["storage"]:
                lines.append(f"  Storage {s['name']}: {s['used'] / s['total']:.0%} full, "
                             f"{_gb(s['total'] - s['used'])} free")
            running = [g for g in n["guests"] if g["status"] == "running"]
            stopped = [g for g in n["guests"] if g["status"] != "running" and not g["template"]]
            lines.append(f"  Running ({len(running)}): " + ", ".join(f"{g['name']} ({g['id']})" for g in running))
            if stopped:
                lines.append(f"  Stopped ({len(stopped)}): " + ", ".join(f"{g['name']} ({g['id']})" for g in stopped))
            if n["backups"]:
                ok = sum(b["ok"] for b in n["backups"])
                last = max(n["backups"], key=lambda b: b["end"])
                when = datetime.fromtimestamp(last["end"], tz).strftime("%a %I:%M %p").replace(" 0", " ")
                lines.append(f"  Backups in the last day: {ok} OK, {len(n['backups']) - ok} failed; last finished {when}")
            else:
                lines.append("  Backups in the last day: none ran")
        for svc in snap["services"]:
            lines.append(f"Service {svc['name']}: {'up' if svc['up'] else 'DOWN'} ({svc['detail']})")
        if not lines:
            return "Server monitoring isn't set up (PVE_URL and PVE_TOKEN in .env)."
        text = "\n".join(lines)
        if focus:
            words = [w for w in focus.lower().split() if len(w) > 2]
            hits = [l for l in lines if any(w in l.lower() for w in words)]
            if hits:
                text = "\n".join(hits) + "\n\n(full status)\n" + text
        return text


def register_monitor_tools(registry, monitor: Monitor) -> None:
    @registry.register(
        "server_status",
        "Check the home servers right now: Proxmox nodes, ZFS pools, disks, storage, containers and "
        "VMs, last night's backups, and watched web services. 'focus' narrows to something specific "
        "('immich', 'backup', 'tankz').",
        {"type": "object", "properties": {"focus": {"type": "string"}}},
    )
    async def server_status(ctx: ToolContext, focus: str = "") -> str:
        if not monitor.enabled:
            return ("Server monitoring isn't set up yet. It needs PVE_URL and PVE_TOKEN (a read-only Proxmox "
                    "API token) in .env; see the README.")
        snap = await monitor.snapshot()
        return monitor.report(snap, ZoneInfo(ctx.settings.timezone), focus)
