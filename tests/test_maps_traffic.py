"""The live-traffic service in the maps container (install/maps-traffic.py). The end-to-end check
against a real Valhalla (speeds written here slow a real route, a closure detours it, the opposite
direction is untouched) needs pyvalhalla and map data, so it isn't part of this suite."""

import importlib.util
import io
import math
import struct
import tarfile
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("maps_traffic", Path(__file__).parents[1] / "install" / "maps-traffic.py")
mt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mt)


def test_speed_records_follow_valhallas_layout():
    v = mt.pack_speed(50)                 # 50 km/h -> 25 in kph/2 units
    assert v & 0x7F == 25 and (v >> 7) & 0x7F == 25
    assert (v >> 28) & 0xFF == 255        # speed1 covers the whole edge
    assert mt.pack_speed(0) & 0x7F == 1   # a standstill isn't a closure
    assert mt.pack_speed(None) & 0x7F == 0 and (mt.pack_speed(None) >> 28) & 0xFF == 255   # closed
    assert mt.pack_speed(400) & 0x7F == 126


def test_area_around_houston_fits_the_free_tiles():
    tiles = mt.tiles_around(29.76, -95.37, 30, 12)
    assert 49 <= len(tiles) <= 81
    runs_a_day = (22 - 6) * 4             # every 15 minutes, 6 AM to 10 PM
    assert len(tiles) * runs_a_day < 6000


def test_tile_pixels_back_to_lon_lat():
    x, y = mt.tile_xy(29.76, -95.37, 12)
    lon, lat = mt.to_lonlat(x, y, 12, 0, 0, 4096)          # top-left corner of the tile
    assert lon <= -95.37 and lat >= 29.76
    assert math.isclose(lon, x / 4096 * 360 - 180)


def make_traffic_tar(path, tile_id, count):
    data = mt.HEADER.pack(tile_id, 0, count, 3, 0, 0) + b"\0" * (8 * count)
    with tarfile.open(path, "w") as tar:
        info = tarfile.TarInfo("2/000/818/660.gph")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))


def test_writes_land_on_the_right_edge_and_old_ones_clear(tmp_path):
    level, tile = 2, 818660
    path = tmp_path / "traffic.tar"
    make_traffic_tar(path, (tile << 3) | level, 10)
    f = mt.TrafficFile(str(path))
    f.open()
    edge = lambda i: level | (tile << 3) | (i << 25)    # Valhalla GraphId
    assert f.write({edge(4): mt.pack_speed(30), edge(99): mt.pack_speed(30)}) == 1   # 99 isn't in the tile

    def record(i):
        with tarfile.open(path) as tar:
            start = tar.getmember("2/000/818/660.gph").offset_data + mt.HEADER.size
        raw = path.read_bytes()[start + 8 * i: start + 8 * i + 8]
        return struct.unpack("<Q", raw)[0]

    assert record(4) == mt.pack_speed(30) and record(3) == 0
    f.write({edge(5): mt.pack_speed(80)})                 # next refresh: 4 has no data any more
    assert record(4) == 0 and record(5) == mt.pack_speed(80)
    f.clear()
    assert record(5) == 0


def test_tomtom_lines_keep_driving_order_and_closures():
    mvt = pytest.importorskip("mapbox_vector_tile")
    data = mvt.encode([{"name": "Traffic flow", "features": [
        {"geometry": "LINESTRING (0 0, 4096 4096)", "properties": {"traffic_level": 42.0}},
        {"geometry": "LINESTRING (4096 4096, 0 0)", "properties": {"road_closure": True}},
        {"geometry": "LINESTRING (0 10, 10 10)", "properties": {"road_type": "Local road"}},   # no speed
    ]}], default_options={"y_coord_down": True})
    lines = mt.decode(data, 965, 1693, 12)
    assert [kph for _, kph in lines] == [42.0, None]
    a, b = lines[0][0]
    assert a[0] < b[0] and a[1] > b[1]                   # top-left to bottom-right: west->east, north->south
    assert lines[1][0][0] == pytest.approx(b)
