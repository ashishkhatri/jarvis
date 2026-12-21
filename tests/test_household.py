"""The Pantry and Budget apps. Their APIs are faked here with the shapes they return (checked
against the real apps); this tests what Jarvis does with them."""

import json

from jarvis import people
from jarvis.app import build
from jarvis.config import Settings
from jarvis.lists import all_lists
from jarvis.tools import ToolContext
from test_core import FakeClient, run


def make(tmp_path, **extra):
    persona = tmp_path / "persona.md"
    persona.write_text("You are Jarvis.")
    s = Settings(data_dir=tmp_path, persona_path=persona, llm_model="fake-model", user_name="sir",
                 pantry_url="http://pantry", pantry_key="pk_test", budget_url="http://budget", budget_key="bk_test",
                 **extra)
    return build(s, client=FakeClient([]))


def tool(j, tool_name, **args):
    return run(j.registry.get(tool_name).run(ToolContext(memory=j.memory, settings=j.settings), args))


class FakePantry:
    def __init__(self):
        self.items = [
            {"id": 1, "product_id": 10, "name": "Milk", "brand": "", "location": "fridge", "quantity": 1,
             "expires_on": "2026-12-22", "days_left": 1, "status": "soon", "opened": 0},
            {"id": 2, "product_id": 11, "name": "Eggs", "brand": "", "location": "fridge", "quantity": 6,
             "expires_on": "2027-01-05", "days_left": 15, "status": "ok", "opened": 0},
            {"id": 3, "product_id": 11, "name": "Eggs", "brand": "", "location": "fridge", "quantity": 12,
             "expires_on": "2027-01-20", "days_left": 30, "status": "ok", "opened": 0},
        ]
        self.finished = [{"product_id": 20, "name": "Butter", "finished_on": "2026-12-01"}]
        self.calls = []

    async def __call__(self, method, url, headers, body=None, verify=True, timeout=10):
        assert headers["Authorization"] == "Bearer pk_test"
        path = url.split("http://pantry", 1)[1]
        self.calls.append((method, path, body))
        if method == "GET" and path.startswith("/api/items"):
            q = path.split("q=", 1)[1].split("&")[0].lower() if "q=" in path else ""
            return 200, {"items": [dict(i) for i in self.items if q in i["name"].lower()]}
        if method == "GET" and path == "/api/summary":
            return 200, {"expired": [], "soon": [i for i in self.items if i["status"] == "soon"]}
        if method == "GET" and path == "/api/finished":
            return 200, {"items": self.finished}
        if method == "POST" and path.endswith("/use"):
            iid = int(path.split("/")[3])
            it = next(i for i in self.items if i["id"] == iid)
            it["quantity"] -= body["quantity"]
            if it["quantity"] <= 0:
                self.items.remove(it)
                if not any(i["product_id"] == it["product_id"] for i in self.items):
                    self.finished.insert(0, {"product_id": it["product_id"], "name": it["name"],
                                             "finished_on": "2026-12-21"})
            return 200, {"item_id": iid, "left": max(it["quantity"], 0), "finished": it["quantity"] <= 0}
        if method == "POST" and path == "/api/items":
            item = {"id": 9, "product_id": 30, "name": body["product"]["name"], "location": body.get("location", "pantry"),
                    "quantity": body["quantity"], "days_left": None, "status": "ok"}
            self.items.append(item)
            return 200, {"item_id": 9, "item": item}
        raise AssertionError((method, path))


def shopping(j):
    return next((l for l in all_lists(j.memory) if l["name"] == "Shopping"), {"items": []})


def test_what_we_have_and_whats_expiring(tmp_path):
    j = make(tmp_path)
    j.brain.pantry.request = FakePantry()
    text = tool(j, "pantry", search="eggs")
    assert "2 item(s)" in text and "6 × Eggs, fridge: expires in 15 days" in text
    assert "Milk, fridge: expires tomorrow" in tool(j, "pantry", expiring=True)


def test_using_it_all_up_puts_it_on_the_shopping_list(tmp_path):
    j = make(tmp_path)
    fake = FakePantry()
    j.brain.pantry.request = fake
    text = tool(j, "pantry_use", name="eggs", quantity=8)
    assert "used 8 Eggs; 10 left" in text
    # the first-expiring carton first
    assert [(p, b["quantity"]) for m, p, b in fake.calls if m == "POST"] == [("/api/items/2/use", 6), ("/api/items/3/use", 2)]
    assert "Shopping list" in tool(j, "pantry_use", name="milk")
    assert [i["text"] for i in shopping(j)["items"]] == ["Milk"]


def test_ambiguous_food_asks(tmp_path):
    j = make(tmp_path)
    fake = FakePantry()
    fake.items.append(dict(fake.items[0], id=4, product_id=12, name="Oat milk"))
    j.brain.pantry.request = fake
    assert tool(j, "pantry_use", name="mil") == "Which one: Milk, Oat milk? Ask the user; don't guess."
    assert "used 1 Milk" in tool(j, "pantry_use", name="milk")      # an exact name wins


def test_ran_out_in_the_app_goes_on_the_list_but_not_old_history(tmp_path):
    j = make(tmp_path)
    fake = FakePantry()
    j.brain.pantry.request = fake
    assert run(j.brain.pantry.ran_out()) == []          # the first look: Butter is old news
    fake.finished.insert(0, {"product_id": 21, "name": "Bread", "finished_on": "2026-12-21"})
    assert run(j.brain.pantry.ran_out()) == ["Bread"]
    assert run(j.brain.pantry.ran_out()) == []
    assert [i["text"] for i in shopping(j)["items"]] == ["Bread"]


def test_expiring_food_is_announced_once(tmp_path):
    from jarvis.pantry import PantryWatch

    j = make(tmp_path)
    j.brain.pantry.request = FakePantry()
    said = []

    async def say(text):
        said.append(text)

    w = PantryWatch(j.brain.pantry, say, lambda: False, "sir")
    run(w.check())
    run(w.check())
    assert said == ["Pardon me, sir. From the pantry: the Milk expires tomorrow."]


def test_adding_food(tmp_path):
    j = make(tmp_path)
    fake = FakePantry()
    j.brain.pantry.request = fake
    text = tool(j, "pantry_add", items=[{"name": "Yogurt", "quantity": 2, "location": "fridge"}])
    assert "Added to the Pantry app: 2 × Yogurt, fridge" in text
    assert fake.calls[-1] == ("POST", "/api/items", {"product": {"name": "Yogurt"}, "quantity": 2, "source": "manual",
                                                     "opened": False, "location": "fridge"})


CATS = [{"id": 1, "name": "Groceries", "kind": "expense"}, {"id": 2, "name": "Gifts", "kind": "expense"},
        {"id": 3, "name": "Paycheck", "kind": "income"}]


class FakeBudget:
    def __init__(self):
        self.tx = [
            {"id": 1, "date": "2026-11-02", "description": "HEB #1", "merchant": "HEB", "merchant_id": 5,
             "amount_cents": -8000, "category_id": 1, "account": "Chase 9743"},
            {"id": 2, "date": "2026-11-20", "description": "HEB #1", "merchant": "HEB", "merchant_id": 5,
             "amount_cents": -9000, "category_id": 1, "account": "Chase 9743"},
            {"id": 3, "date": "2026-12-05", "description": "COSTCO", "merchant": "COSTCO", "merchant_id": 6,
             "amount_cents": -12000, "category_id": 1, "account": "Chase 9743"},
        ]
        self.calls = []

    async def __call__(self, method, url, headers, body=None, verify=True, timeout=10):
        from urllib.parse import parse_qs, urlparse

        assert headers["Authorization"] == "Bearer bk_test"
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.calls.append((method, u.path, q, body))
        if u.path == "/api/meta":
            return 200, {"categories": CATS}
        if method == "GET" and u.path == "/api/transactions":
            items = [t for t in self.tx if (not q.get("merchant_id") or t["merchant_id"] == int(q["merchant_id"]))
                     and (not q.get("q") or q["q"].lower() in t["description"].lower())
                     and (not q.get("from") or t["date"] >= q["from"]) and (not q.get("to") or t["date"] <= q["to"])]
            items.sort(key=lambda t: t["date"], reverse=True)
            return 200, {"items": items, "total": len(items), "net_cents": sum(t["amount_cents"] for t in items)}
        if method == "GET" and u.path == "/api/recurring":
            return 200, {"items": [
                {"merchant": "NETFLIX", "category_id": 1, "active": True, "dismissed": False, "days_until": 2,
                 "next_date": "2026-12-23", "amount_cents": 1549, "label": "Monthly", "varies": False},
                {"merchant": "EMPLOYER", "category_id": 3, "active": True, "dismissed": False, "days_until": 3,
                 "next_date": "2026-12-24", "amount_cents": 400000, "label": "Every 2 weeks", "varies": False},
                {"merchant": "GYM", "category_id": 1, "active": False, "dismissed": False, "days_until": 1,
                 "next_date": "2026-12-22", "amount_cents": 4000, "label": "Monthly", "varies": False}]}
        if method == "PATCH" and u.path.startswith("/api/transactions/"):
            return 200, {"ok": True}
        if method == "POST" and u.path == "/api/transactions":
            return 200, {"ok": True, "id": 99}
        raise AssertionError((method, u.path))


def test_spending_by_merchant(tmp_path):
    j = make(tmp_path)
    j.brain.budget.request = FakeBudget()
    text = tool(j, "spending", search="heb", start="2026-11-01", end="2026-11-30")
    assert "2 transaction(s), $170.00 spent" in text


def test_upcoming_bills_skip_income_and_stopped_ones(tmp_path):
    j = make(tmp_path)
    j.brain.budget.request = FakeBudget()
    text = tool(j, "upcoming_bills")
    assert "NETFLIX: $15.49, monthly, due 2026-12-23 (in 2 days)" in text
    assert "EMPLOYER" not in text and "GYM" not in text


def test_recategorize_and_cash(tmp_path):
    j = make(tmp_path)
    fake = FakeBudget()
    j.brain.budget.request = fake
    j.brain.budget.today = lambda: __import__("datetime").date(2026, 12, 21)
    assert "is now Gifts" in tool(j, "recategorize", search="costco", category="gifts")
    assert fake.calls[-1][1] == "/api/transactions/3" and fake.calls[-1][3] == {"category_id": 2}
    assert "Several match" in tool(j, "recategorize", search="heb", category="gifts")
    text = tool(j, "add_cash_purchase", description="Farmers market", amount=23.5, category="groceries")
    assert "$23.50 cash at Farmers market" in text
    assert fake.calls[-1][3] == {"date": "2026-12-21", "description": "Farmers market", "amount_cents": -2350,
                                 "account": "Cash", "category_id": 1}


def test_unknown_voices_get_nothing_from_the_budget(tmp_path):
    j = make(tmp_path)
    fake = FakeBudget()
    j.brain.budget.request = fake
    token = people.CURRENT.set(people.unknown_person(j.memory))
    try:
        for name in ("spending", "upcoming_bills", "unusual_charges"):
            assert "Only people whose voices I know" in tool(j, name)
        assert "Only people whose voices I know" in tool(j, "add_cash_purchase", description="x", amount=1)
    finally:
        people.CURRENT.reset(token)
    assert fake.calls == []
    # someone he knows can
    token = people.CURRENT.set(people.Person(name="Julie", address="ma'am", calendar="Julie"))
    try:
        assert "NETFLIX" in tool(j, "upcoming_bills")
    finally:
        people.CURRENT.reset(token)


def test_unusual_charges_are_pushed_not_spoken(tmp_path):
    from jarvis.budget import BudgetWatch

    j = make(tmp_path)
    fake = FakeBudget()
    j.brain.budget.request = fake
    j.brain.budget.today = lambda: __import__("datetime").date(2026, 12, 21)
    pushed = []

    async def push(text):
        pushed.append(text)

    w = BudgetWatch(j.brain.budget, push)
    run(w.check())                                     # the first look: all seen
    fake.tx += [
        {"id": 4, "date": "2026-12-20", "description": "HEB #1", "merchant": "HEB", "merchant_id": 5,
         "amount_cents": -30000, "category_id": 1, "account": "Chase 9743"},      # ~3.5x usual
        {"id": 5, "date": "2026-12-20", "description": "HEB #1", "merchant": "HEB", "merchant_id": 5,
         "amount_cents": -8500, "category_id": 1, "account": "Chase 9743"},       # normal
        {"id": 6, "date": "2026-12-21", "description": "NEW SHOP", "merchant": "NEW SHOP", "merchant_id": 7,
         "amount_cents": -6000, "category_id": 1, "account": "Chase 9743"},       # new, over $50
        {"id": 7, "date": "2026-12-21", "description": "PAY", "merchant": "EMPLOYER", "merchant_id": 8,
         "amount_cents": 400000, "category_id": 3, "account": "Chase 9743"},      # money in
    ]
    run(w.check())
    assert len(pushed) == 1
    assert "$300.00 at HEB on 2026-12-20 (Chase 9743): usually $85.00" in pushed[0]
    assert "$60.00 at NEW SHOP on 2026-12-21 (Chase 9743): first charge from this merchant" in pushed[0]
    assert "EMPLOYER" not in pushed[0] and "$85.00 at" not in pushed[0]
    run(w.check())
    assert len(pushed) == 1
    assert "NEW SHOP" in tool(j, "unusual_charges")


def test_without_settings_there_are_no_tools(tmp_path):
    persona = tmp_path / "persona.md"
    persona.write_text("You are Jarvis.")
    j = build(Settings(data_dir=tmp_path, persona_path=persona, llm_model="fake-model"), client=FakeClient([]))
    assert j.registry.get("pantry") is None and j.registry.get("spending") is None
    assert json.dumps(j.registry.schemas())   # still fine
