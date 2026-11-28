"""The Jarvis phone app: a small web app (installable on Android's home screen) served by Jarvis.

Chat by typing or hold-to-talk, see today and the week, log trackers with one tap, and
approve or deny actions. It runs inside the same Jarvis process as the room, so it shares
his memory, approvals and reminders.

Security: Jarvis can act for you, so the app requires a password (WEB_PASSWORD in .env);
with no password set, the app is switched off. Sessions are random tokens kept only as hashes.
When exposed through a reverse proxy, put an extra login in front (e.g. Cloudflare Access).

(No `from __future__ import annotations` here: FastAPI must see the real types of the route
parameters, which are imported inside create_web_app.)
"""


import asyncio
import base64
import hashlib
import hmac
import io
import json
import logging
import secrets
import time
import wave
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
SESSION_DAYS = 90
COOKIE = "jarvis_session"
PHONE_SESSION = "phone"


# --- auth --------------------------------------------------------------------------------
class WebAuth:
    def __init__(self, memory, password: str):
        self.memory = memory
        self.password = password
        self._failures: list[float] = []

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def _sessions(self) -> dict[str, float]:
        try:
            return json.loads(self.memory.get("web_sessions") or "{}")
        except ValueError:
            return {}

    def _save(self, sessions: dict[str, float]) -> None:
        self.memory.put("web_sessions", json.dumps(sessions))

    def locked_out(self) -> bool:
        now = time.time()
        self._failures = [t for t in self._failures if now - t < 600]
        return len(self._failures) >= 10

    def login(self, password: str) -> str | None:
        if not self.password or self.locked_out():
            return None
        if not hmac.compare_digest(password.encode(), self.password.encode()):
            self._failures.append(time.time())
            return None
        token = secrets.token_urlsafe(32)
        sessions = {h: t for h, t in self._sessions().items() if time.time() - t < SESSION_DAYS * 86400}
        sessions[self._hash(token)] = time.time()
        self._save(sessions)
        return token

    def check(self, token: str | None) -> bool:
        if not token or not self.password:
            return False
        created = self._sessions().get(self._hash(token))
        return created is not None and time.time() - created < SESSION_DAYS * 86400

    def logout(self, token: str | None) -> None:
        if token:
            sessions = self._sessions()
            sessions.pop(self._hash(token), None)
            self._save(sessions)


# --- what the app shows and does ------------------------------------------------------
def wav_bytes(audio, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(audio.tobytes())
    return buf.getvalue()


class WebService:
    def __init__(self, jarvis, stt=None, tts=None):
        self.j = jarvis
        self.stt = stt
        self.tts = tts

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.j.settings.timezone)

    def today(self, days: int = 7) -> dict:
        from .routines import agenda, day_heading

        today = datetime.now(self.tz).date()
        out = []
        for i in range(days):
            d = date.fromordinal(today.toordinal() + i)
            out.append({"date": d.isoformat(), "heading": day_heading(d, today),
                        "items": agenda(self.j.memory, self.tz, d, today)})
        return {"days": out, "trackers": self.trackers(), "approvals": self.approvals()}

    def trackers(self) -> list[dict]:
        from .trackers import all_trackers, status_text

        return [{"id": t["id"], "name": t["name"], "status": status_text(self.j.memory, t, self.tz)}
                for t in all_trackers(self.j.memory)]

    async def log_tracker(self, tracker_id: int) -> str:
        rows = self.j.memory._query("SELECT name FROM trackers WHERE id=?", (tracker_id,))
        if not rows:
            return "No such tracker."
        tool = self.j.registry.get("log_event")
        result = await tool.run(self.j.context(session=PHONE_SESSION, channel="phone"),
                                {"tracker": rows[0]["name"]})
        return result.split(" WARNING:")[0] + (" (That was early.)" if "WARNING" in result else "")

    def approvals(self) -> list[dict]:
        out = []
        for r in self.j.memory.pending_approvals():
            d = dict(r)
            try:
                d["args"] = json.loads(d.get("args") or "{}")
            except (TypeError, ValueError):
                pass
            out.append(d)
        return out

    async def approve(self, approval_id: int) -> str:
        return await self.j.gate.approve(approval_id, self.j.context(session=PHONE_SESSION, channel="phone"))

    def deny(self, approval_id: int) -> str:
        return self.j.gate.deny(approval_id)

    async def chat(self, text: str) -> str:
        return await self.j.brain.respond(text, session=PHONE_SESSION, channel="phone")

    def history(self, limit: int = 30) -> list[dict]:
        rows = self.j.memory.recent_messages(PHONE_SESSION, limit)
        return [{"role": r["role"], "text": r["content"], "at": r["created"]} for r in rows]

    async def voice(self, data: bytes) -> dict:
        """A hold-to-talk clip from the phone: transcribe, answer, and speak the answer back."""
        import numpy as np

        if self.stt is None or self.tts is None:
            from .voice.engines import Transcriber, make_speaker

            s = self.j.settings
            self.stt = self.stt or Transcriber(s.stt_model, s.stt_device, s.stt_compute)
            self.tts = self.tts or make_speaker(s)
        from faster_whisper.audio import decode_audio

        samples = await asyncio.to_thread(decode_audio, io.BytesIO(data), 16000)
        audio = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
        heard = (await asyncio.to_thread(self.stt.transcribe, audio)).strip()
        if not heard:
            return {"heard": "", "reply": "", "audio": None}
        reply = await self.j.brain.respond(heard, session=PHONE_SESSION, channel="voice")
        from .voice.engines import speakable

        speech, rate = await asyncio.to_thread(self.tts.synthesize, speakable(reply))
        return {"heard": heard, "reply": reply,
                "audio": base64.b64encode(wav_bytes(speech, rate)).decode() if speech.size else None}


# --- the FastAPI app ------------------------------------------------------------------------
def create_web_app(jarvis, stt=None, tts=None):
    from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
    from fastapi.responses import FileResponse, JSONResponse
    from pydantic import BaseModel

    s = jarvis.settings
    auth = WebAuth(jarvis.memory, s.web_password)
    svc = WebService(jarvis, stt, tts)
    app = FastAPI(title="Jarvis", docs_url=None, redoc_url=None, openapi_url=None)

    class LoginIn(BaseModel):
        password: str

    class ChatIn(BaseModel):
        text: str

    def user(request: Request) -> str:
        token = request.cookies.get(COOKIE)
        if not auth.check(token):
            raise HTTPException(status_code=401, detail="Please sign in.")
        return token

    @app.post("/api/login")
    async def login(body: LoginIn, response: Response):
        token = auth.login(body.password)
        if not token:
            await asyncio.sleep(1)  # slow down guessing
            raise HTTPException(status_code=401, detail="Wrong password." if not auth.locked_out()
                                else "Too many attempts. Try again in a few minutes.")
        response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                            secure=s.web_public_url.startswith("https"), samesite="strict")
        return {"ok": True, "name": s.user_name}

    @app.post("/api/logout")
    async def logout(request: Request, response: Response):
        auth.logout(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    async def me(_: str = Depends(user)):
        return {"ok": True, "name": s.user_name}

    @app.get("/api/today")
    async def today(_: str = Depends(user)):
        return svc.today()

    @app.get("/api/history")
    async def history(_: str = Depends(user)):
        return svc.history()

    @app.post("/api/chat")
    async def chat(body: ChatIn, _: str = Depends(user)):
        try:
            return {"reply": await svc.chat(body.text)}
        except Exception as exc:
            log.exception("phone chat failed")
            raise HTTPException(status_code=502, detail=f"Jarvis couldn't answer: {exc}") from exc

    @app.post("/api/voice")
    async def voice(audio: UploadFile = File(...), _: str = Depends(user)):
        data = await audio.read()
        if len(data) > 10_000_000:
            raise HTTPException(status_code=413, detail="That recording is too long.")
        try:
            return await svc.voice(data)
        except Exception as exc:
            log.exception("phone voice failed")
            raise HTTPException(status_code=502, detail=f"Jarvis couldn't answer: {exc}") from exc

    @app.get("/api/trackers")
    async def trackers(_: str = Depends(user)):
        return svc.trackers()

    @app.post("/api/trackers/{tracker_id}/log")
    async def log_tracker(tracker_id: int, _: str = Depends(user)):
        return {"result": await svc.log_tracker(tracker_id), "trackers": svc.trackers()}

    @app.get("/api/approvals")
    async def approvals(_: str = Depends(user)):
        return svc.approvals()

    @app.post("/api/approvals/{approval_id}/approve")
    async def approve(approval_id: int, _: str = Depends(user)):
        return {"result": await svc.approve(approval_id)}

    @app.post("/api/approvals/{approval_id}/deny")
    async def deny(approval_id: int, _: str = Depends(user)):
        return {"result": svc.deny(approval_id)}

    @app.get("/health")
    async def health():
        return {"jarvis": "ok"}

    def static(name: str, media: str | None = None):
        async def handler():
            resp = FileResponse(STATIC / name, media_type=media)
            resp.headers["Cache-Control"] = "no-cache"
            return resp
        return handler

    app.get("/")(static("index.html"))
    app.get("/app.js")(static("app.js", "text/javascript"))
    app.get("/style.css")(static("style.css", "text/css"))
    app.get("/sw.js")(static("sw.js", "text/javascript"))
    app.get("/manifest.webmanifest")(static("manifest.webmanifest", "application/manifest+json"))
    app.get("/icon.svg")(static("icon.svg", "image/svg+xml"))

    @app.exception_handler(HTTPException)
    async def errors(request, exc):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app


async def serve_web(jarvis, stt=None, tts=None) -> None:
    """Run the phone app inside an existing asyncio loop (alongside the room and scheduler)."""
    import uvicorn

    s = jarvis.settings
    if not s.web_password:
        log.info("Phone app is off: set WEB_PASSWORD in .env to turn it on.")
        return
    config = uvicorn.Config(create_web_app(jarvis, stt, tts), host=s.host, port=s.port,
                            log_level="warning", proxy_headers=True, forwarded_allow_ips="*")
    log.info("Phone app on http://%s:%s", s.host, s.port)
    try:
        await uvicorn.Server(config).serve()
    except SystemExit:  # e.g. the port is taken: keep the rest of Jarvis running
        log.error("The phone app couldn't start on port %s (is something else using it?)", s.port)
