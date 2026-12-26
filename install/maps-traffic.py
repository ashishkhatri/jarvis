"""Live traffic for Jarvis Maps.

Every few minutes this downloads TomTom's traffic-flow tiles for the area around home (area-wide
road speeds: TomTom never sees a trip), matches each TomTom road segment to Valhalla's roads with
Valhalla's own map matching, and writes the speeds into Valhalla's live-traffic file. Valhalla
reads that file straight from disk, so routes asked for "now" use the new speeds immediately.

Runs inside the maps container as maps-traffic.service. Settings come from /etc/maps/traffic.env:
  TOMTOM_KEY            required
  TRAFFIC_CENTER        "lat,lon"; normally Jarvis sends home's location instead
  TRAFFIC_RADIUS_KM     area covered around the center (30)
  TRAFFIC_EVERY_MIN     minutes between refreshes (15)
  TRAFFIC_HOURS         local hours to refresh in, e.g. 6-22; outside them speeds are cleared
  TRAFFIC_DAILY_TILES   hard cap on TomTom tiles a day (6000; the free tier is ~6,600/day)
  TRAFFIC_ZOOM          tile zoom (12)
  TRAFFIC_ROAD_TYPES    TomTom road types to fetch (0,1,2,3,4,5: motorways down to major local roads)
HTTP on port 8003: GET /status, GET /area?lat=..&lon=.. (sets the center).
"""
from __future__ import annotations

import json
import logging
import math
import os
import statistics
import struct
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("maps-traffic")

TILE_URL = "https://api.tomtom.com/traffic/map/4/tile/flow/absolute/{z}/{x}/{y}.pbf"
LAYER = "Traffic flow"
HEADER = struct.Struct("<QQIIII")   # tile id, last update, directed edge count, version, spare, spare
STALE_AFTER = 30 * 60               # speeds older than this are cleared


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


# ---------- Valhalla's live-traffic file ----------

def pack_speed(kph: float | None) -> int:
    """One TrafficSpeed record (valhalla/baldr/traffic_tile.h): the same speed over the whole edge.
    None means closed (speed 0). Speeds are stored as kph/2 in 7 bits; 0 would mean closed, so a
    standstill is stored as 2 kph."""
    if kph is None:
        s = 0
    else:
        s = max(1, min(126, round(kph / 2)))
    # overall, speed1-3 (7 bits each), breakpoint1 = 255 (speed1 covers the whole edge)
    return s | (s << 7) | (s << 14) | (s << 21) | (255 << 28)


class TrafficFile:
    """Writes speeds in place in traffic.tar (Valhalla memory-maps it, so writes show up live)."""

    def __init__(self, path: str):
        self.path = path
        self.inode = None
        self.tiles: dict[int, tuple[int, int]] = {}   # tile id -> (offset of its first edge, edge count)
        self.written: set[int] = set()

    def open(self) -> None:
        tiles = {}
        with tarfile.open(self.path) as tar, open(self.path, "rb") as f:
            for m in tar.getmembers():
                if not m.name.endswith(".gph"):
                    continue
                f.seek(m.offset_data)
                tile_id, _, count, _, _, _ = HEADER.unpack(f.read(HEADER.size))
                tiles[tile_id] = (m.offset_data + HEADER.size, count)
        self.tiles = tiles
        self.inode = os.stat(self.path).st_ino
        self.written = set()
        self.clear_all()
        log.info("traffic file: %d tiles", len(tiles))

    def changed(self) -> bool:
        """maps-update swaps in a new road network (and with it a new traffic file)."""
        try:
            return os.stat(self.path).st_ino != self.inode
        except FileNotFoundError:
            return False

    def _where(self, edge_id: int) -> int | None:
        level, tile, index = edge_id & 0x7, (edge_id >> 3) & 0x3FFFFF, (edge_id >> 25) & 0x1FFFFF
        found = self.tiles.get((tile << 3) | level)
        if not found or index >= found[1]:
            return None
        return found[0] + 8 * index

    def write(self, speeds: dict[int, int]) -> int:
        fd = os.open(self.path, os.O_RDWR)
        try:
            done = 0
            for edge_id in self.written - speeds.keys():
                pos = self._where(edge_id)
                if pos is not None:
                    os.pwrite(fd, b"\0" * 8, pos)
            for edge_id, value in speeds.items():
                pos = self._where(edge_id)
                if pos is not None:
                    os.pwrite(fd, struct.pack("<Q", value), pos)
                    done += 1
            self.written = set(speeds)
            return done
        finally:
            os.close(fd)

    def clear(self) -> None:
        self.write({})

    def clear_all(self) -> None:
        fd = os.open(self.path, os.O_RDWR)
        try:
            for start, count in self.tiles.values():
                os.pwrite(fd, b"\0" * (8 * count), start)
        finally:
            os.close(fd)


# ---------- tiles ----------

def tile_xy(lat: float, lon: float, z: int) -> tuple[int, int]:
    n = 2 ** z
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return x, y


def tiles_around(lat: float, lon: float, radius_km: float, z: int) -> list[tuple[int, int]]:
    dlat = radius_km / 111.32
    dlon = radius_km / (111.32 * math.cos(math.radians(lat)))
    x0, y0 = tile_xy(lat + dlat, lon - dlon, z)
    x1, y1 = tile_xy(lat - dlat, lon + dlon, z)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def to_lonlat(x: int, y: int, z: int, px: float, py: float, extent: int) -> tuple[float, float]:
    n = 2 ** z
    lon = (x + px / extent) / n * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + py / extent) / n))))
    return lon, lat


def decode(data: bytes, x: int, y: int, z: int) -> list[tuple[list[tuple[float, float]], float | None]]:
    """TomTom flow tile -> [(line as (lon, lat) points in driving order, kph or None if closed)].
    Each direction of a two-way road is its own line, drawn in its direction of travel."""
    import mapbox_vector_tile
    layer = mapbox_vector_tile.decode(data, default_options={"y_coord_down": True}).get(LAYER)
    if not layer:
        return []
    extent = layer.get("extent", 4096)
    out = []
    for f in layer["features"]:
        props = f.get("properties", {})
        kph = None if props.get("road_closure") else props.get("traffic_level")
        if kph is None and not props.get("road_closure"):
            continue
        geom = f["geometry"]
        lines = [geom["coordinates"]] if geom["type"] == "LineString" else \
            geom["coordinates"] if geom["type"] == "MultiLineString" else []
        for line in lines:
            if len(line) >= 2:
                out.append(([to_lonlat(x, y, z, px, py, extent) for px, py in line],
                            None if kph is None else float(kph)))
    return out


# ---------- matching TomTom lines to Valhalla edges ----------

class Matcher:
    def __init__(self, config_path: str):
        import valhalla
        self.actor = valhalla.Actor(config_path)
        self.cache: dict[tuple, list[int]] = {}

    def edges(self, line: list[tuple[float, float]]) -> list[int]:
        key = tuple((round(lon, 5), round(lat, 5)) for lon, lat in line)
        if key in self.cache:
            return self.cache[key]
        req = {
            "shape": [{"lat": lat, "lon": lon} for lon, lat in line],
            "costing": "auto",
            "shape_match": "map_snap",
            "filters": {"attributes": ["edge.id"], "action": "include"},
            "trace_options": {"search_radius": 25},
        }
        try:
            res = json.loads(self.actor.trace_attributes(json.dumps(req)))
            ids = [e["id"] for e in res.get("edges", []) if "id" in e]
        except Exception:
            ids = []
        if len(self.cache) > 300_000:
            self.cache.clear()
        self.cache[key] = ids
        return ids


# ---------- the service ----------

class Traffic:
    def __init__(self):
        self.key = os.environ.get("TOMTOM_KEY", "").strip()
        self.valhalla_config = os.environ.get("VALHALLA_CONFIG", "/var/lib/maps/valhalla/valhalla.json")
        self.state_path = os.environ.get("TRAFFIC_STATE", "/var/lib/maps/traffic-state.json")
        self.radius = env_float("TRAFFIC_RADIUS_KM", 30)
        self.every = env_float("TRAFFIC_EVERY_MIN", 15) * 60
        self.zoom = int(env_float("TRAFFIC_ZOOM", 12))
        self.daily_cap = int(env_float("TRAFFIC_DAILY_TILES", 6000))
        self.road_types = os.environ.get("TRAFFIC_ROAD_TYPES", "0,1,2,3,4,5").replace(" ", "")
        start, _, end = os.environ.get("TRAFFIC_HOURS", "6-22").partition("-")
        self.hours = (int(start or 6), int(end or 22))
        self.lock = threading.Lock()
        self.state = self._load()
        if os.environ.get("TRAFFIC_CENTER"):
            lat, lon = (float(v) for v in os.environ["TRAFFIC_CENTER"].split(","))
            self.state["center"] = [lat, lon]
        with open(self.valhalla_config) as f:
            self.file = TrafficFile(json.load(f)["mjolnir"]["traffic_extract"])
        self.file.open()
        self.matcher = Matcher(self.valhalla_config)
        self.state["last_refresh"] = 0
        self.state["edges"] = 0

    def _load(self) -> dict:
        try:
            with open(self.state_path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def tiles_used_today(self) -> int:
        today = date.today().isoformat()
        if self.state.get("day") != today:
            self.state["day"], self.state["tiles_today"] = today, 0
        return self.state.get("tiles_today", 0)

    def set_center(self, lat: float, lon: float) -> None:
        old = self.state.get("center")
        self.state["center"] = [lat, lon]
        self._save()
        if old != [lat, lon]:
            log.info("area center set to %.4f,%.4f", lat, lon)
            threading.Thread(target=self.refresh, daemon=True).start()

    def in_hours(self, now: datetime) -> bool:
        return self.hours[0] <= now.hour < self.hours[1]

    def fetch(self, x: int, y: int) -> bytes:
        query = urllib.parse.urlencode({"key": self.key, "roadTypes": f"[{self.road_types}]", "margin": "0"})
        url = TILE_URL.format(z=self.zoom, x=x, y=y) + "?" + query
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.read()

    def refresh(self) -> str:
        if not self.lock.acquire(blocking=False):
            return "already refreshing"
        try:
            if not self.key:
                return "no TOMTOM_KEY in /etc/maps/traffic.env"
            if not self.state.get("center"):
                return "no area yet (Jarvis sends home's location)"
            lat, lon = self.state["center"]
            tiles = tiles_around(lat, lon, self.radius, self.zoom)
            if self.tiles_used_today() + len(tiles) > self.daily_cap:
                msg = f"daily tile cap reached ({self.state['tiles_today']}/{self.daily_cap})"
                self.state["last_error"] = msg
                return msg
            began = time.time()
            with ThreadPoolExecutor(4) as pool:
                results = list(pool.map(lambda t: self._fetch_one(*t), tiles))
            self.state["tiles_today"] += sum(1 for r in results if r is not None)
            if all(r is None for r in results):
                self._save()
                return self.state.get("last_error", "no tiles")
            found: dict[int, list] = {}
            lines = 0
            for (x, y), data in zip(tiles, results):
                if data is None:
                    continue
                for line, kph in decode(data, x, y, self.zoom):
                    lines += 1
                    for edge_id in self.matcher.edges(line):
                        found.setdefault(edge_id, []).append(kph)
            speeds = {e: pack_speed(None if None in v else statistics.median(v)) for e, v in found.items()}
            if self.file.changed():
                self.file.open()
            written = self.file.write(speeds)
            self.state.update(last_refresh=time.time(), edges=written, lines=lines, last_error="",
                              seconds=round(time.time() - began, 1))
            self._save()
            msg = f"{len(tiles)} tiles, {lines} TomTom segments, {written} roads updated in {self.state['seconds']}s"
            log.info(msg)
            return msg
        except Exception as exc:   # keep the service alive; the error shows in /status and the journal
            log.exception("refresh failed")
            self.state["last_error"] = str(exc)
            return str(exc)
        finally:
            self.lock.release()

    def _fetch_one(self, x: int, y: int) -> bytes | None:
        try:
            return self.fetch(x, y)
        except urllib.error.HTTPError as exc:
            reason = "TomTom rejected the key or the daily limit is used up" if exc.code in (401, 403) else f"HTTP {exc.code}"
            self.state["last_error"] = reason
            log.warning("tile %s/%s: %s", x, y, reason)
        except Exception as exc:
            self.state["last_error"] = str(exc)
            log.warning("tile %s/%s: %s", x, y, exc)
        return None

    def tick(self) -> None:
        now = datetime.now()
        if self.file.changed():
            self.file.open()
            self.state["last_refresh"] = 0
        age = time.time() - self.state.get("last_refresh", 0)
        if self.in_hours(now) and age >= self.every:
            self.refresh()
            age = time.time() - self.state.get("last_refresh", 0)
        if self.file.written and age > STALE_AFTER:
            self.file.clear()
            self.state["edges"] = 0
            log.info("cleared speeds older than %d minutes", STALE_AFTER // 60)

    def status(self) -> dict:
        last = self.state.get("last_refresh", 0)
        return {
            "center": self.state.get("center"),
            "has_key": bool(self.key),
            "last_refresh": datetime.fromtimestamp(last).isoformat(timespec="seconds") if last else None,
            "roads_with_live_speed": len(self.file.written),
            "tomtom_segments": self.state.get("lines", 0),
            "tiles_today": self.tiles_used_today(),
            "daily_cap": self.daily_cap,
            "refresh_seconds": self.state.get("seconds"),
            "last_error": self.state.get("last_error", ""),
        }


def serve(traffic: Traffic, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(url.query)
            if url.path == "/area":
                try:
                    traffic.set_center(float(q["lat"][0]), float(q["lon"][0]))
                except (KeyError, ValueError):
                    return self._send(400, {"error": "need lat and lon"})
                return self._send(200, traffic.status())
            if url.path == "/refresh":
                return self._send(200, {"result": traffic.refresh(), **traffic.status()})
            if url.path in ("/", "/status"):
                return self._send(200, traffic.status())
            self._send(404, {"error": "not found"})

        def _send(self, code: int, body: dict):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    traffic = Traffic()
    threading.Thread(target=serve, args=(traffic, int(env_float("TRAFFIC_PORT", 8003))), daemon=True).start()
    log.info("live traffic ready (key %s, area %s)", "set" if traffic.key else "missing", traffic.state.get("center"))
    while True:
        traffic.tick()
        time.sleep(60)


if __name__ == "__main__":
    main()
