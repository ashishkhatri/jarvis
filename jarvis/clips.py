"""Voice clips of pushed messages, so tapping a notification opens Jarvis and he reads it to you.

Each clip is kept for KEEP_HOURS as <id>.wav plus <id>.txt in the data folder's clips/.
"""

from __future__ import annotations

import re
import secrets
import time
from pathlib import Path

KEEP_HOURS = 48
_ID = re.compile(r"^[A-Za-z0-9_-]{8,40}$")


class Clips:
    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def save(self, text: str, wav: bytes) -> str:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.prune()
        cid = secrets.token_urlsafe(12)
        (self.folder / f"{cid}.wav").write_bytes(wav)
        (self.folder / f"{cid}.txt").write_text(text, encoding="utf-8")
        return cid

    def _path(self, cid: str, ext: str) -> Path | None:
        if not _ID.match(cid or ""):
            return None
        p = self.folder / f"{cid}.{ext}"
        return p if p.is_file() else None

    def text(self, cid: str) -> str | None:
        p = self._path(cid, "txt")
        return p.read_text(encoding="utf-8") if p else None

    def audio(self, cid: str) -> bytes | None:
        p = self._path(cid, "wav")
        return p.read_bytes() if p else None

    def prune(self) -> None:
        cutoff = time.time() - KEEP_HOURS * 3600
        for p in self.folder.glob("*.*"):
            if p.suffix in (".wav", ".txt") and p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
