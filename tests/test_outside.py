"""Checks the phone runs over cellular, relayed by Jarvis to Uptime Kuma push monitors."""

from urllib.parse import parse_qs, urlsplit

import jarvis.outside as outside
from jarvis.outside import OutsideChecks, parse, push_url
from asgi_client import Client
from jarvis.web import create_web_app
from test_core import make
from test_web import run

KUMA = "http://192.168.1.60:3001/api/push/abc123?status=up&msg=OK&ping="
ENTRY = f"Plex|http://203.0.113.7:32400/identity|machineIdentifier|{KUMA}"


def test_entries_are_read_and_bad_ones_skipped():
    checks = parse(ENTRY + " ; broken entry ; Jarvis|https://jarvis.example.com||" + KUMA)
    assert [(c.name, c.expect) for c in checks] == [("Plex", "machineIdentifier"), ("Jarvis", "")]


def test_push_url_replaces_kumas_example_query():
    u = urlsplit(push_url(KUMA, False, "HTTP 503", 812))
    assert u.path == "/api/push/abc123"
    assert parse_qs(u.query) == {"status": ["down"], "msg": ["HTTP 503"], "ping": ["812"]}


def test_the_phone_gets_the_checks_but_not_the_push_urls(tmp_path, monkeypatch):
    j, _ = make(tmp_path, [])
    j.settings.web_password = "pw"
    j.settings.outside_checks = ENTRY       # read when the web app starts
    sent = []

    async def fake_request(method, url, headers, body=None, verify=True, timeout=10):
        sent.append(url)
        return 200, {"ok": True}

    monkeypatch.setattr(outside, "request_json", fake_request)
    c2 = Client(create_web_app(j))
    assert c2.post("/api/login", json={"password": "pw"}).status_code == 200
    got = c2.get("/api/outside-checks").json()
    assert got["checks"] == [{"name": "Plex", "url": "http://203.0.113.7:32400/identity", "expect": "machineIdentifier"}]
    assert "push" not in str(got)
    r = c2.post("/api/outside-checks/result", json={"name": "Plex", "ok": True, "ms": 240, "detail": "HTTP 200"})
    assert r.json() == {"result": "up"}
    q = parse_qs(urlsplit(sent[0]).query)
    assert q["status"] == ["up"] and q["ping"] == ["240"] and "cellular" in q["msg"][0]
    assert c2.post("/api/outside-checks/result", json={"name": "Plex", "skipped": True}).json() == {"result": "skipped"}
    assert len(sent) == 1                                   # no cellular: nothing sent to Kuma
    c2.post("/api/logout")
    assert c2.get("/api/outside-checks").status_code == 401       # signed-in phones only


def test_kuma_unreachable_is_reported_back(tmp_path):
    class S:
        outside_checks = ENTRY
    o = OutsideChecks(S())

    async def down(*a, **k):
        raise outside.HttpError("connection refused")
    o.request = down
    assert run(o.report({"name": "Plex", "ok": False, "detail": "timed out"})).startswith("couldn't reach Uptime Kuma")
    assert run(o.report({"name": "Nope", "ok": True})) == "unknown check"


def test_gatus_gets_a_post_with_the_token():
    entry = ("Plex|https://plex.example.com/identity|machineIdentifier|"
             "http://192.168.1.61:8080/api/v1/endpoints/outside_plex/external|s3cret")

    class S:
        outside_checks = entry
    o = OutsideChecks(S())
    sent = []

    async def fake(method, url, headers, body=None, verify=True, timeout=10):
        sent.append((method, url, headers))
        return 200, None
    o.request = fake
    assert run(o.report({"name": "Plex", "ok": False, "ms": 15000, "detail": "SocketTimeoutException"})) == "down"
    method, url, headers = sent[0]
    u = urlsplit(url)
    assert method == "POST" and u.path == "/api/v1/endpoints/outside_plex/external"
    assert parse_qs(u.query) == {"success": ["false"], "error": ["SocketTimeoutException"], "duration": ["15000ms"]}
    assert headers == {"Authorization": "Bearer s3cret"}
    assert "s3cret" not in str(o.for_phone())
