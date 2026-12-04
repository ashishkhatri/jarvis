"""Server monitoring against a fake Proxmox API."""

from __future__ import annotations

import asyncio
import copy
import time
from zoneinfo import ZoneInfo

import pytest

import jarvis.monitor as mon
from jarvis.http import HttpError

from test_core import make
from test_scheduler import at, setup

CHI = ZoneInfo("America/Chicago")

HEALTHY = {
    "/nodes": [{"node": "pve", "status": "online", "cpu": 0.12, "mem": 40e9, "maxmem": 128e9, "uptime": 864000}],
    "/nodes/pve/disks/zfs": [{"name": "tankz", "health": "ONLINE", "alloc": 4e12, "size": 16e12}],
    "/nodes/pve/disks/list": [{"devpath": "/dev/sda", "model": "WDC 8TB", "health": "PASSED"},
                              {"devpath": "/dev/nvme0n1", "model": "Samsung 990", "health": "PASSED", "wearout": 97}],
    "/nodes/pve/storage": [{"storage": "local-zfs", "active": 1, "used": 300e9, "total": 1e12}],
    "/nodes/pve/lxc": [{"vmid": 114, "name": "jarvis", "status": "running"},
                       {"vmid": 105, "name": "immich", "status": "running"}],
    "/nodes/pve/qemu": [],
    "/nodes/pve/tasks": [{"id": "vzdump:1", "status": "OK", "endtime": int(time.time()) - 3600}],
}


class FakePVE:
    def __init__(self):
        self.data = copy.deepcopy(HEALTHY)
        self.down = False
        self.urls = {}

    async def get_json(self, url, headers=None, verify=True, timeout=10):
        if self.down:
            raise HttpError("couldn't reach 192.168.1.10: refused")
        assert headers["Authorization"] == "PVEAPIToken=jarvis@pve!monitor=secret"
        path = url.split("/api2/json", 1)[1].split("?")[0]
        return {"data": self.data[path]}

    async def check_url(self, url, timeout=8):
        return self.urls.get(url, (True, "200"))


@pytest.fixture
def pve(monkeypatch):
    fake = FakePVE()
    monkeypatch.setattr(mon, "get_json", fake.get_json)
    monkeypatch.setattr(mon, "check_url", fake.check_url)
    return fake


def configure(j):
    j.settings.pve_url = "https://192.168.1.10:8006"
    j.settings.pve_token = "jarvis@pve!monitor=secret"
    j.settings.watch_urls = "Immich=http://192.168.1.20:2283"
    return j.brain.monitor


def run(coro):
    return asyncio.run(coro)


def test_healthy_servers_raise_nothing_and_the_report_has_the_details(tmp_path, pve):
    j, _ = make(tmp_path, [])
    m = configure(j)
    assert run(m.check()) == ([], [])
    assert m.context_line(CHI).startswith("Servers: all healthy")
    report = run(j.registry.get("server_status").run(j.context(), {}))
    for bit in ["Node pve: up 10 days", "ZFS pool tankz: ONLINE, 25% used of 16.0 TB",
                "all passing health checks", "Storage local-zfs: 30% full", "jarvis (114), immich (105)",
                "Backups in the last day: 1 OK, 0 failed", "Service Immich: up"]:
        assert bit in report, bit


def test_problems_are_reported_once_and_fixes_are_noticed(tmp_path, pve):
    j, _ = make(tmp_path, [])
    m = configure(j)
    run(m.check())
    pve.data["/nodes/pve/disks/zfs"][0]["health"] = "DEGRADED"
    pve.data["/nodes/pve/lxc"][1]["status"] = "stopped"
    pve.data["/nodes/pve/storage"][0]["used"] = 0.95e12
    new, fixed = run(m.check())
    assert {p["text"] for p in new} == {"The tankz ZFS pool is DEGRADED.", "immich (LXC 105) has stopped.",
                                        "Storage local-zfs is 95% full (50 GB left)."}
    assert next(p for p in new if "tankz" in p["text"])["severity"] == "critical"
    assert run(m.check()) == ([], [])                                  # not repeated, still stopped
    assert "tankz ZFS pool is DEGRADED" in m.context_line(CHI)
    pve.data = copy.deepcopy(HEALTHY)
    new, fixed = run(m.check())
    assert new == [] and {p["fixed"] for p in fixed} == {
        "The tankz ZFS pool is healthy again.", "immich is running again.", "Storage local-zfs has room again."}


def test_an_unreachable_api_doesnt_make_problems_look_fixed(tmp_path, pve):
    j, _ = make(tmp_path, [])
    m = configure(j)
    pve.data["/nodes/pve/disks/zfs"][0]["health"] = "DEGRADED"
    run(m.check())
    pve.down = True
    for _ in range(2):
        assert run(m.check()) == ([], [])
    new, fixed = run(m.check())                                        # third failure in a row
    assert [p["text"] for p in new] == ["I can't reach the Proxmox server (couldn't reach 192.168.1.10: refused)."]
    assert fixed == [] and "DEGRADED" in m.context_line(CHI)


def test_a_service_must_fail_twice_before_it_counts(tmp_path, pve):
    j, _ = make(tmp_path, [])
    m = configure(j)
    pve.urls["http://192.168.1.20:2283"] = (False, "Connection refused")
    assert run(m.check())[0] == []
    assert [p["text"] for p in run(m.check())[0]] == ["Immich isn't answering (Connection refused)."]


def test_failed_backup_is_a_warning(tmp_path, pve):
    j, _ = make(tmp_path, [])
    m = configure(j)
    pve.data["/nodes/pve/tasks"][0]["status"] = "ERROR: no space left"
    [p] = run(m.check())[0]
    assert p["severity"] == "warning" and "backup on pve failed" in p["text"]


def test_scheduler_speaks_critical_problems_at_night_and_holds_warnings(tmp_path, pve):
    j, _, sch, said, clock = setup(tmp_path, [], at(2026, 12, 4, 2, 0))   # 2 AM: quiet hours
    j.settings.quiet_start, j.settings.quiet_end = "22:00", "07:00"
    m = configure(j)
    run(sch.tick())
    pve.data["/nodes/pve/disks/zfs"][0]["health"] = "DEGRADED"
    pve.data["/nodes/pve/lxc"][1]["status"] = "stopped"
    clock.t = at(2026, 12, 4, 2, 10)
    run(sch.tick())
    assert said == ["Pardon me, sir. A problem with the servers: The tankz ZFS pool is DEGRADED."]
    assert j.memory.take_held() == ["Server problem overnight: immich (LXC 105) has stopped."]


def test_not_set_up(tmp_path):
    j, _ = make(tmp_path, [])
    assert j.brain.monitor.context_line(CHI) is None
    assert "isn't set up yet" in run(j.registry.get("server_status").run(j.context(), {}))


def test_watch_list_parsing():
    assert mon.watch_list("Immich=http://a:2283, https://vault.example.com/x") == [
        ("Immich", "http://a:2283"), ("vault.example.com", "https://vault.example.com/x")]
