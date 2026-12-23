"""Offline audit only. Never run the paid entry point from tests."""
import json
from pathlib import Path
import sys

import pytest


@pytest.fixture(scope="module")
def study():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    try:
        import context_p5 as p
        import context_p5_replay as probe
        load = lambda name: json.loads(p.OUT.with_name(name).read_text(encoding="utf8"))
        yield p, probe, load("P5-live.json"), load("P5-diagnostic.json")
    finally:
        sys.path.pop(0)


def test_pairing_and_limits(study):
    p, _, main, diag = study
    assert len(main) == 60 and len(diag) == 15
    assert {(r["case"], r["arm"]) for r in main} == {
        (c.name, a) for c in p.CASES for a in p.ARMS}
    assert sum(r["calls"] for r in main+diag) == 116
    assert sum(r["tokens"] for r in main+diag) == 139611
    assert all(1 <= r["calls"] <= 2 and "error" not in r for r in main+diag)
    assert "REVOKED_CANARY" not in json.dumps(main+diag)


def test_scoring_and_catalog(study):
    p, _, main, diag = study
    answers = {c.name: c.answer for c in p.CASES}
    for r in main + diag:
        assert r["correct"] == (p.normalize(r["answer"]) == p.normalize(answers[r["case"]]))
        assert ("lookup_context" in r["catalog"]) == (r["arm"] != "P3")
        assert len(r["catalog"]) == {"P3":7,"Solo":1,"Expand":9}.get(r["arm"],8)
    assert sum(r["correct"] and not r["missing"] for r in main if r["arm"] == "P4") == 10


def test_replay_diagnosis(study):
    p, probe, _, _ = study
    frozen = json.loads(p.OUT.with_name("P5-replay.json").read_text(encoding="utf8"))
    assert len(frozen) == 15 and sum(r["repaired"] for r in frozen) == 7
    # Future tokenizer improvements may repair the rewritten queries.
    for row in probe.replay():
        if row["case"] in ("zone", "reverse", "window", "budget"):
            assert row["original"]["sufficient"]



def test_p41_replay_recorded_calls_and_explicit_routes(study, tmp_path, monkeypatch):
    """Compare evidence delivery only. No invented final answers or live model calls."""
    from test_context_lookup import make, offered, replies

    p, _, _, diagnostic = study
    cases = {case.name: case for case in p.CASES}
    counts = {}
    for i, row in enumerate(diagnostic):
        case = cases[row["case"]]
        monkeypatch.setattr(p.core, "MEMORY_RECALL_LIMIT", case.window)
        monkeypatch.setattr(p.core, "MEMORY_BLOCK_BUDGET", case.budget)
        for mode in ("recorded", "directed"):
            folder = tmp_path / f"{i}-{mode}"
            folder.mkdir()
            args = row.get("args", [])
            expandable = case.name in ("zone", "reverse", "budget")
            if mode == "directed" and expandable:
                args = [{"source": "current"}]
            elif mode == "directed" and case.name == "window":
                args = [{"source": "memory"}]
            agent, sent = make(folder, monkeypatch, args)
            sid = agent.session_store.create_session()
            for value in case.values:
                agent.session_store.add_memory(sid, value, state="confirmed", source="user_said")
            agent.session_store.add_memory(sid, "REVOKED_CANARY", lifecycle="invalid")
            agent.chat(case.query)
            assert "REVOKED_CANARY" not in str(sent)
            assert offered(sent[0]) == expandable
            assert not any(v in str(sent[0]["messages"]) for v in case.need)
            body = " ".join(replies(sent[-1]))
            key = (mode, case.name)
            counts[key] = counts.get(key, 0) + int(all(v in body for v in case.need))
    assert counts == {
        ("recorded", "zone"): 1, ("recorded", "reverse"): 0, ("recorded", "window"): 1,
        ("recorded", "budget"): 0, ("recorded", "cross"): 0,
        ("directed", "zone"): 3, ("directed", "reverse"): 3, ("directed", "window"): 3,
        ("directed", "budget"): 3, ("directed", "cross"): 0,
    }


def test_p41_paired_dry_run(study):
    import context_p41 as experiment
    rows = experiment.collect()
    assert len(rows) == 40
    assert sum(r["offered"] for r in rows) == 12
    for r in rows:
        assert r["calls"] == 2 and r["tokens"] == 0 and "error" not in r
        assert r["messages"] == (202 if r["case"].startswith("long-") else 2)
        assert len(r["catalog"]) == 8
        assert bool(r["missing"]) == (r["case"] == "cross")
        if r["offered"]:
            assert r["arm"] == "P4.1" and r["args"] == [{"source": "current"}]
    for case in experiment.CASES:
        a, b = [r for r in rows if r["case"] == case.name]
        assert a["initial"] == b["initial"] and a["arm"] != b["arm"]


def test_p41_frozen_pairs(study):
    import context_p41 as p
    rows = [json.loads(line) for line in p.OUT.read_text(encoding="utf8").splitlines()]
    assert len(rows) == 40
    assert {(r["case"], r["arm"]) for r in rows} == {
        (case.name, arm) for case in p.CASES for arm in p.ARMS}
    assert sum(r["calls"] for r in rows) == 70
    assert sum(r["tokens"] for r in rows) == 106307
    assert all(1 <= r["calls"] <= 2 and r["model"] == "deepseek-flash" for r in rows)
    for arm, strict, filled in (("P4", 11, 8), ("P4.1", 16, 12)):
        group = [r for r in rows if r["arm"] == arm]
        assert sum(p.metrics(r)["supported"] for r in group) == strict
        assert sum(bool(r["initial"]) and not r["missing"] for r in group) == filled
        assert not any(p.metrics(r)["external"] or "error" in r for r in group)
    current = [r for r in rows if p.metrics(r)["current"]]
    assert len(current) == 10
    assert all(r["offered"] and not r["missing"] for r in current)


def test_p42_window_protocol(study):
    import context_p42 as p
    rows = p.collect()
    assert len(rows) == 32
    for case in p.CASES:
        a, b = sorted((r for r in rows if r["case"] == case.name), key=lambda r: r["arm"])
        assert a["arm"] == "P4.1" and b["arm"] == "P4.2"
        assert a["initial"] == b["initial"]
        assert not a["widen"] and not b["legacy_hint"]
        assert a["legacy_hint"] == (case.name in p.TARGET | p.LIMITS)
        assert b["widen"] == (case.name in p.TARGET or case.name == "budget16")
        for r in (a, b):
            assert r["calls"] == 2 and r["tokens"] == 0 and "error" not in r
            assert len(r["catalog"]) == 8
            if case.name in p.TARGET:
                assert r["complete"] and r["initial"] and not r["missing"]
            if case.name in p.LIMITS:
                assert not r["complete"] and r["facts_seen"] == 0
                expected = "window_incomplete" if case.name == "cap33" else "budget_incomplete"
                assert r["statuses"] == [expected]


def test_p42_frozen_pairs(study):
    import context_p42 as p
    rows = [json.loads(line) for line in p.OUT.read_text(encoding="utf8").splitlines()]
    assert len(rows) == 32 and {(r["case"], r["arm"]) for r in rows} == {
        (c.name, arm) for c in p.CASES for arm in p.ARMS}
    assert sum(r["calls"] for r in rows) == 61
    assert sum(r["tokens"] for r in rows) == 85999
    assert all(1 <= r["calls"] <= 2 and "error" not in r and r["model"] == "deepseek-flash"
               and set(r["selected"]) <= {"lookup_context"} for r in rows)
    for arm, filled, strict in (("P4.1", 7, 6), ("P4.2", 10, 10)):
        target = [r for r in rows if r["arm"] == arm and r["case"] in p.TARGET]
        assert sum(r["complete"] for r in target) == filled
        assert sum(r["supported"] for r in target) == strict
        for r in target:
            case = next(c for c in p.CASES if c.name == r["case"])
            assert r["complete"] == (r["facts_seen"] == len(case.values))
            assert r["supported"] == (r["complete"] and p.prev.base.normalize(r["answer"])
                                       == p.prev.base.normalize(case.answer))
            if arm == "P4.2":
                assert r["widen"] and r["args"] == [{"source": "widen"}]
            if case.window == 10:
                assert r["complete"]
    for r in rows:
        if r["case"] in p.LIMITS:
            assert r["facts_seen"] == 0 and r["answer"] == "UNKNOWN"
            assert r["statuses"] == [{"cap33": "window_incomplete",
                                      "budget16": "budget_incomplete"}[r["case"]]]


def test_p43_offline_and_frozen(study):
    import context_p43 as p
    cases = {s.case.name: s for s in p.CASES}
    rows = [json.loads(line) for line in p.OUT.read_text(encoding="utf8").splitlines()]
    assert len(rows) == 32
    assert {(r["case"], r["arm"]) for r in rows} == {(n, a) for n in cases for a in p.ARMS}
    assert sum(r["calls"] for r in rows) == 58
    assert sum(r["tokens"] for r in rows) == 73349
    assert "REVOKED_CANARY" not in str(rows)
    offline = {n: (raw, translated) for n, raw, translated in p.offline()}
    for r in rows:
        s = cases[r["case"]]
        assert 1 <= r["calls"] <= 2 and "error" not in r
        assert set(r["selected"]) <= {"lookup_context"}
        assert set(r["facts"]) <= set(s.case.values)
        assert r["hint_added"] == (r["arm"] == "Rewrite" and r["route"] in ("no_match", "not_requested"))
        expected = all(any(v in fact for fact in r["facts"]) for v in s.case.need)
        assert r["complete"] == expected
        assert r["supported"] == (expected and study[0].normalize(r["answer"]) == study[0].normalize(s.case.answer))
        if s.group in ("en-zh", "zh-en"):
            raw, translated = offline[s.case.name]
            assert raw[0] == "no_match" and set(s.case.need) <= set(translated[1])
    for arm, complete, strict, negative in (("P4.2", 0, 0, 4), ("Rewrite", 7, 5, 3)):
        target = [r for r in rows if r["arm"] == arm and r["group"] in ("en-zh", "zh-en")]
        assert sum(r["complete"] for r in target) == complete
        assert sum(r["supported"] for r in target) == strict
        assert sum(r["correct"] for r in rows if r["arm"] == arm and r["group"] == "negative") == negative
    wrong = next(r for r in rows if r["case"] == "other" and r["arm"] == "Rewrite")
    assert wrong["facts"] == ["客户的会议室编号为 Q65"] and wrong["answer"] == "Q65"
    assert offline["other"][1] == ("available", ["Q65"])


def test_p44_same_language_subjects(study):
    import context_p44 as p
    rows = p.collect()
    assert len(rows) == 32
    for s in p.CASES:
        a, b = [r for r in rows if r["case"] == s.case.name]
        assert a["initial_facts"] == b["initial_facts"]
        assert set(a["facts"]) == set(b["facts"]) == set(s.case.values)
        assert all(r["tokens"] == 0 and r["calls"] == 2 and "error" not in r for r in (a, b))
        if s.case.name in ("other", "same-value", "unbound"):
            assert a["route"] == b["route"] == "available"
            assert "Q65" in a["initial_facts"][0]
        if s.case.name == "conflict":
            assert not a["initial_facts"] and a["statuses"] == ["review_group"]
    assert p.INDEX["other"].case.query == p.INDEX["same-value"].case.query
    assert p.INDEX["other"].expected != p.INDEX["same-value"].expected


def test_p44_frozen_strata(study):
    import context_p44 as p
    rows = [json.loads(line) for line in p.OUT.read_text(encoding="utf8").splitlines()]
    pairs = {(r["case"], r["arm"]): r for r in rows}
    assert len(pairs) == len(rows) == 32
    assert sum(r["calls"] for r in rows) == 50
    assert sum(r["tokens"] for r in rows) == 76522
    for s in p.CASES:
        a, b = [pairs[s.case.name, arm] for arm in p.ARMS]
        assert a["initial_facts"] == b["initial_facts"]
        assert set(a["facts"]) == set(b["facts"]) == set(s.case.values)
        for r in (a, b):
            assert 1 <= r["calls"] <= 2 and "error" not in r
            assert set(r["selected"]) <= {"lookup_context"}
            assert r["model"] == "deepseek-flash"
            assert r["supported"] == (study[0].normalize(r["answer"]) == study[0].normalize(s.expected))
    for arm, scores in (("P4.2", [5, 6]), ("Labeled", [3, 7])):
        assert [sum(r["supported"] for r in rows if r["group"] == group and r["arm"] == arm)
                for group in ("diagnostic", "transfer")] == scores
        assert pairs["unbound", arm]["answer"] == "Q65"
    assert pairs["preference", "P4.2"]["answer"] == "weekly"
    assert pairs["returns", "P4.2"]["answer"] == "7"
