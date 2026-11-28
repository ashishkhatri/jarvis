"""Tool registry.

A tool is a Python function plus a JSON schema the model sees. Tools can declare that
they need the user's approval, either always or depending on their arguments. Tools that
need approval are never run directly by the model: the approval gate holds them.
"""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

# A tool receives a ToolContext plus its own keyword arguments and returns a string.
ToolFunc = Callable[..., str | Awaitable[str]]
NeedsApproval = bool | Callable[[dict], bool]


@dataclass
class ToolContext:
    """What a tool can see: shared services, plus who is asking and from where."""

    memory: Any
    settings: Any
    session: str = "default"
    channel: str = "text"  # text | voice
    extras: dict = field(default_factory=dict)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: ToolFunc
    needs_approval: NeedsApproval = False

    def requires_approval(self, args: dict) -> bool:
        if callable(self.needs_approval):
            return bool(self.needs_approval(args))
        return bool(self.needs_approval)

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    async def run(self, ctx: ToolContext, args: dict) -> str:
        result = self.func(ctx, **args)
        if inspect.isawaitable(result):
            result = await result
        return result if isinstance(result, str) else json.dumps(result)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(
        self,
        name: str,
        description: str,
        parameters: dict | None = None,
        needs_approval: NeedsApproval = False,
    ) -> Callable[[ToolFunc], ToolFunc]:
        params = parameters or {"type": "object", "properties": {}, "required": []}

        def decorator(func: ToolFunc) -> ToolFunc:
            if name in self._tools:
                raise ValueError(f"Tool {name!r} registered twice")
            self._tools[name] = Tool(name, description, params, func, needs_approval)
            return func

        return decorator

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self._tools.values()]
