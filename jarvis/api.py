"""HTTP API. Room units, the web app and your tests all talk to this one Jarvis."""

from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .app import Jarvis, build

log = logging.getLogger(__name__)


class ChatIn(BaseModel):
    text: str
    session: str = "default"
    channel: str = "text"


class ChatOut(BaseModel):
    reply: str


def create_app(jarvis: Jarvis | None = None) -> FastAPI:
    j = jarvis or build()
    app = FastAPI(title="Jarvis", version="0.1.0")

    @app.post("/chat", response_model=ChatOut)
    async def chat(body: ChatIn) -> ChatOut:
        try:
            reply = await j.brain.respond(body.text, session=body.session, channel=body.channel)
        except Exception as exc:
            log.exception("chat failed")
            raise HTTPException(status_code=502, detail=f"Model call failed: {exc}") from exc
        return ChatOut(reply=reply)

    @app.get("/health")
    async def health() -> dict:
        status = {"jarvis": "ok", "model": "unknown"}
        try:
            models = await j.brain.client.models.list()
            ids = [m.id for m in models.data]
            status["model"] = "ok" if j.settings.llm_model in ids else f"loaded: {ids}"
        except Exception as exc:
            status["model"] = f"unreachable: {exc}"
        return status

    @app.get("/approvals")
    async def approvals() -> list[dict]:
        return [dict(r) for r in j.memory.pending_approvals()]

    @app.post("/approve/{approval_id}")
    async def approve(approval_id: int) -> dict:
        return {"result": await j.gate.approve(approval_id, j.context(channel="text"))}

    @app.post("/deny/{approval_id}")
    async def deny(approval_id: int) -> dict:
        return {"result": j.gate.deny(approval_id)}

    return app
