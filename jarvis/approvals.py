"""Confirm-first gate.

The model can *ask* for a risky action, but only an explicit approval runs it. In Phase 6 a
notifier sends an Approve / Deny push to your phone; until then, approve from the CLI
(`jarvis approve <id>`) or the API (`POST /approve/<id>`).
"""

from __future__ import annotations

import json
import logging
from typing import Awaitable, Callable

from .tools import ToolContext, ToolRegistry

log = logging.getLogger(__name__)

# notifier(approval_id, tool_name, args) -> None ; set in Phase 6 (ntfy).
Notifier = Callable[[int, str, dict], Awaitable[None] | None]


class ApprovalGate:
    def __init__(self, memory, registry: ToolRegistry, notifier: Notifier | None = None):
        self.memory = memory
        self.registry = registry
        self.notifier = notifier

    async def request(self, tool_name: str, args: dict) -> str:
        approval_id = self.memory.create_approval(tool_name, args)
        log.info("Approval #%s requested: %s %s", approval_id, tool_name, args)
        if self.notifier:
            try:
                res = self.notifier(approval_id, tool_name, args)
                if hasattr(res, "__await__"):
                    await res
            except Exception:  # never let a notification failure run the action
                log.exception("Approval notifier failed for #%s", approval_id)
        return (
            f"Approval #{approval_id} requested. The action has NOT been done yet. In one short "
            "sentence, say exactly what will happen and ask the user to answer yes or no."
        )

    async def approve(self, approval_id: int, ctx: ToolContext) -> str:
        row = self.memory.get_approval(approval_id)
        if row is None:
            return f"No approval #{approval_id}."
        if row["status"] != "pending":
            return f"Approval #{approval_id} is already {row['status']}."
        tool = self.registry.get(row["tool"])
        if tool is None:
            self.memory.set_approval(approval_id, "failed", "tool no longer exists")
            return f"Tool {row['tool']} no longer exists."
        try:
            result = await tool.run(ctx, json.loads(row["args"]))
        except Exception as exc:
            self.memory.set_approval(approval_id, "failed", str(exc))
            return f"Approved, but it failed: {exc}"
        self.memory.set_approval(approval_id, "approved", result)
        return result

    def deny(self, approval_id: int) -> str:
        row = self.memory.get_approval(approval_id)
        if row is None:
            return f"No approval #{approval_id}."
        if row["status"] != "pending":
            return f"Approval #{approval_id} is already {row['status']}."
        self.memory.set_approval(approval_id, "denied")
        return f"Approval #{approval_id} denied."
