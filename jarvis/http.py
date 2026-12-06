"""A small JSON-over-HTTP helper for local services (Proxmox, Home Assistant), using only the
standard library so nothing extra needs installing."""

from __future__ import annotations

import asyncio
import json
import ssl
import urllib.error
import urllib.request


class HttpError(Exception):
    pass


def _request(method: str, url: str, headers: dict, body, verify: bool, timeout: float):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "User-Agent": "jarvis-assistant", "Accept": "application/json",
        **({"Content-Type": "application/json"} if data else {}), **headers})
    ctx = None
    if url.startswith("https") and not verify:  # home servers usually have self-signed certificates
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise HttpError(f"{exc.code} {exc.reason}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HttpError(f"couldn't reach {url.split('/')[2]}: {getattr(exc, 'reason', exc)}") from exc


async def request_json(method: str, url: str, headers: dict | None = None, body=None,
                       verify: bool = True, timeout: float = 10):
    """(status, parsed JSON) for a request, run in a thread so it doesn't block Jarvis."""
    return await asyncio.to_thread(_request, method, url, headers or {}, body, verify, timeout)


def _get_text(url: str, timeout: float, limit: int) -> tuple[str, str]:
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) jarvis-assistant/1.0 (home briefing)",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html, */*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(limit)
            charset = resp.headers.get_content_charset() or "utf-8"
            return resp.geturl(), raw.decode(charset, "replace")
    except urllib.error.HTTPError as exc:
        raise HttpError(f"{exc.code} {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HttpError(f"couldn't reach {url.split('/')[2]}: {getattr(exc, 'reason', exc)}") from exc


async def get_text(url: str, timeout: float = 12, limit: int = 3_000_000) -> tuple[str, str]:
    """(final URL after redirects, body text) for a web page or feed."""
    return await asyncio.to_thread(_get_text, url, timeout, limit)


async def get_json(url: str, headers: dict | None = None, verify: bool = True, timeout: float = 10):
    return (await request_json("GET", url, headers, None, verify, timeout))[1]


async def check_url(url: str, timeout: float = 8) -> tuple[bool, str]:
    """(up, detail) for a web service: any answer below 500 counts as up."""
    def probe():
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "jarvis-monitor"}),
                                        timeout=timeout, context=ctx) as r:
                return True, str(r.status)
        except urllib.error.HTTPError as exc:
            return exc.code < 500, str(exc.code)
        except Exception as exc:  # unreachable, refused, timed out
            return False, str(getattr(exc, "reason", exc))
    return await asyncio.to_thread(probe)
