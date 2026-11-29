"""Lists: shopping, to-dos, packing, anything that's a list of things to tick off."""

from __future__ import annotations

from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS lists (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS list_items (
    id INTEGER PRIMARY KEY,
    list_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ensure_schema(memory) -> None:
    with memory._lock:
        memory._db.executescript(SCHEMA)
        memory._db.commit()


def all_lists(memory) -> list[dict]:
    out = []
    for r in memory._query("SELECT * FROM lists ORDER BY id"):
        items = memory._query("SELECT id, text, done FROM list_items WHERE list_id=? ORDER BY done, id", (r["id"],))
        out.append({"id": r["id"], "name": r["name"], "items": [dict(i) | {"done": bool(i["done"])} for i in items]})
    return out


def find_list(memory, name: str):
    rows = memory._query("SELECT * FROM lists ORDER BY id")
    low = name.strip().lower().removesuffix(" list").strip()
    for r in rows:
        if r["name"].lower() == low or r["name"].lower().removesuffix(" list") == low:
            return r
    hits = [r for r in rows if low and (low in r["name"].lower() or r["name"].lower() in low)]
    return hits[0] if len(hits) == 1 else None


def create_list(memory, name: str) -> int:
    name = name.strip()
    name = name[0].upper() + name[1:] if name else "List"
    existing = find_list(memory, name)
    if existing:
        return existing["id"]
    return memory._exec("INSERT INTO lists(name, created) VALUES (?, ?)", (name, _now())).lastrowid


def add_items(memory, list_id: int, items: list[str]) -> list[str]:
    present = {r["text"].lower() for r in memory._query(
        "SELECT text FROM list_items WHERE list_id=? AND done=0", (list_id,))}
    added = []
    for text in items:
        text = text.strip()
        if text and text.lower() not in present:
            memory._exec("INSERT INTO list_items(list_id, text, created) VALUES (?, ?, ?)", (list_id, text, _now()))
            present.add(text.lower())
            added.append(text)
    return added


def _match_items(memory, list_id: int, words: str):
    rows = memory._query("SELECT * FROM list_items WHERE list_id=? ORDER BY done, id", (list_id,))
    low = words.strip().lower()
    exact = [r for r in rows if r["text"].lower() == low]
    return exact or [r for r in rows if low and low in r["text"].lower()]


def summary(lst: dict) -> str:
    todo = [i["text"] for i in lst["items"] if not i["done"]]
    done = len(lst["items"]) - len(todo)
    head = f"{lst['name']} (list #{lst['id']})"
    body = ", ".join(todo) if todo else "nothing to get or do"
    return f"{head}: {body}" + (f" ({done} ticked off)" if done else "")


def register_list_tools(registry, memory) -> None:
    ensure_schema(memory)

    def get_or_make(name: str):
        lst = find_list(memory, name)
        if lst is None:
            create_list(memory, name)
            lst = find_list(memory, name)
        return lst

    @registry.register(
        "add_to_list",
        "Add items to a list (shopping, to-do, packing...). The list is created if it doesn't exist.",
        {"type": "object", "properties": {
            "list": {"type": "string", "description": "e.g. 'shopping', 'to-do'"},
            "items": {"type": "array", "items": {"type": "string"}},
        }, "required": ["list", "items"]},
    )
    def add_to_list(ctx, list: str, items: list) -> str:
        lst = get_or_make(list)
        added = add_items(memory, lst["id"], [str(i) for i in items])
        skipped = len(items) - len(added)
        return (f"Added to {lst['name']}: {', '.join(added) or 'nothing new'}"
                + (f" ({skipped} already on it)" if skipped else "") + ".")

    @registry.register(
        "check_off",
        "Tick items off a list (bought, done). Use remove_from_list to delete them instead.",
        {"type": "object", "properties": {
            "list": {"type": "string"}, "items": {"type": "array", "items": {"type": "string"}},
        }, "required": ["list", "items"]},
    )
    def check_off(ctx, list: str, items: list) -> str:
        lst = find_list(memory, list)
        if lst is None:
            return f"There's no {list!r} list."
        done, missing = [], []
        for word in items:
            hits = [r for r in _match_items(memory, lst["id"], str(word)) if not r["done"]]
            if hits:
                memory._exec("UPDATE list_items SET done=1 WHERE id=?", (hits[0]["id"],))
                done.append(hits[0]["text"])
            else:
                missing.append(str(word))
        return (f"Ticked off: {', '.join(done) or 'nothing'}."
                + (f" Not on the list: {', '.join(missing)}." if missing else ""))

    @registry.register(
        "remove_from_list",
        "Delete items from a list. With clear_done=true, removes everything already ticked off.",
        {"type": "object", "properties": {
            "list": {"type": "string"}, "items": {"type": "array", "items": {"type": "string"}},
            "clear_done": {"type": "boolean"},
        }, "required": ["list"]},
    )
    def remove_from_list(ctx, list: str, items: list | None = None, clear_done: bool = False) -> str:
        lst = find_list(memory, list)
        if lst is None:
            return f"There's no {list!r} list."
        removed = []
        if clear_done:
            n = memory._exec("DELETE FROM list_items WHERE list_id=? AND done=1", (lst["id"],)).rowcount
            removed.append(f"{n} ticked-off item(s)")
        for word in items or []:
            hits = _match_items(memory, lst["id"], str(word))
            if hits:
                memory._exec("DELETE FROM list_items WHERE id=?", (hits[0]["id"],))
                removed.append(hits[0]["text"])
        return f"Removed from {lst['name']}: {', '.join(removed) or 'nothing'}."

    @registry.register(
        "show_lists",
        "What's on the lists. Give a list name for just that one.",
        {"type": "object", "properties": {"list": {"type": "string"}}},
    )
    def show_lists(ctx, list: str | None = None) -> str:
        lists = all_lists(memory)
        if list:
            lst = find_list(memory, list)
            if lst is None:
                return f"There's no {list!r} list. Lists: {', '.join(l['name'] for l in lists) or 'none'}."
            lists = [l for l in lists if l["id"] == lst["id"]]
        return "\n".join(summary(l) for l in lists) or "No lists yet."

    @registry.register(
        "delete_list",
        "Delete a whole list and everything on it.",
        {"type": "object", "properties": {"list": {"type": "string"}}, "required": ["list"]},
        needs_approval=True,
    )
    def delete_list(ctx, list: str) -> str:
        lst = find_list(memory, list)
        if lst is None:
            return f"There's no {list!r} list."
        memory._exec("DELETE FROM list_items WHERE list_id=?", (lst["id"],))
        memory._exec("DELETE FROM lists WHERE id=?", (lst["id"],))
        return f"Deleted the {lst['name']} list."
