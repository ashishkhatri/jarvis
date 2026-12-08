import asyncio
from dataclasses import replace

from jarvis import evals
from jarvis.evals import Case, judge


def result(**kw):
    base = {"name": "x", "say": "x", "reply": "Done, sir.", "tools": [], "model_calls": 1,
            "prompt_tokens": 9000, "seconds": 1.0, "error": None}
    return {**base, **kw}


def test_judging():
    assert judge(Case("t", "what time is it", fast=True), result(model_calls=0)) == []
    assert "called the model" in judge(Case("t", "x", fast=True), result())[0]
    assert judge(Case("t", "x", tools=["control_home|home_status"]), result(tools=["home_status"])) == []
    assert judge(Case("t", "x", tools=["game_stats"]), result(tools=["web_search"])) == ["didn't use game_stats"]
    probs = judge(Case("t", "x", none_of=evals.CANT, max_tools=1, max_prompt_tokens=5000),
                  result(reply="I can't browse the web.", tools=["a", "b"]))
    assert len(probs) == 3
    assert judge(Case("t", "x"), result(reply="")) == ["said nothing"]
    assert judge(Case("t", "x"), result(error="Boom")) == ["crashed: Boom"]


def test_runs_in_a_sandbox_and_records_outside_actions(tmp_path, monkeypatch):
    from test_core import make
    j, client = make(tmp_path, ["It's sunny, sir."])
    j.memory.log("phone", "user", "real history")
    settings = replace(j.settings, data_dir=tmp_path)
    made = {}

    def fake_build(s):
        made["data_dir"] = s.data_dir
        jj, _ = make(s.data_dir, ["It's sunny, sir."])
        return jj
    monkeypatch.setattr("jarvis.app.build", fake_build)
    monkeypatch.setattr(evals, "CASES", [Case("weather", "what's the weather?", any_of=["sunny"])])
    report = asyncio.run(evals.run(settings))
    assert made["data_dir"] != tmp_path                  # not the real data folder
    assert report["results"][0]["problems"] == []
    assert (tmp_path / "eval-runs").exists()             # saved for comparison
    # the real database is untouched
    assert not j.memory._query("SELECT 1 FROM messages WHERE session='eval'")
