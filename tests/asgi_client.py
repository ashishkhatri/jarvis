"""A tiny in-process HTTP client for ASGI apps (no network, no extra packages)."""

from __future__ import annotations

import asyncio
import json as _json
from http.cookies import SimpleCookie
from urllib.parse import urlsplit


class Response:
    def __init__(self, status, headers, body):
        self.status_code = status
        self.headers = headers
        self.content = body
        self.text = body.decode(errors="replace")

    def json(self):
        return _json.loads(self.content)


class Client:
    def __init__(self, app):
        self.app = app
        self.cookies: dict[str, str] = {}

    def request(self, method, url, json=None, data: bytes | None = None, headers=None) -> Response:
        return asyncio.run(self._request(method, url, json, data, headers or {}))

    async def _request(self, method, url, json, data, headers):
        parts = urlsplit(url)
        body = _json.dumps(json).encode() if json is not None else (data or b"")
        hdrs = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        if json is not None:
            hdrs.append((b"content-type", b"application/json"))
        if self.cookies:
            hdrs.append((b"cookie", "; ".join(f"{k}={v}" for k, v in self.cookies.items()).encode()))
        hdrs.append((b"content-length", str(len(body)).encode()))
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
                 "scheme": "http", "path": parts.path, "raw_path": parts.path.encode(),
                 "query_string": parts.query.encode(), "headers": hdrs, "client": ("test", 1),
                 "server": ("test", 80), "root_path": ""}
        sent = False
        out = {"status": 0, "headers": [], "body": b""}

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.sleep(3600)

        async def send(message):
            if message["type"] == "http.response.start":
                out["status"] = message["status"]
                out["headers"] = [(k.decode(), v.decode()) for k, v in message["headers"]]
            elif message["type"] == "http.response.body":
                out["body"] += message.get("body", b"")

        await self.app(scope, receive, send)
        for k, v in out["headers"]:
            if k == "set-cookie":
                c = SimpleCookie()
                c.load(v)
                for name, morsel in c.items():
                    if morsel["max-age"] == "0" or 'expires=Thu, 01 Jan 1970' in v:
                        self.cookies.pop(name, None)
                    else:
                        self.cookies[name] = morsel.value
        return Response(out["status"], dict(out["headers"]), out["body"])

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)

    def delete(self, url, **kw):
        return self.request("DELETE", url, **kw)
