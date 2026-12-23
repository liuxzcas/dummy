"""R2.5 replay without paid API requests."""
import json
from pathlib import Path
import sys

import pytest


@pytest.fixture(scope="module")
def frozen():
    scripts = str(Path(__file__).resolve().parents[1] / "scripts")
    sys.path.insert(0, scripts)
    try:
        import context_delivery_live as m
        import context_delivery_diagnostic as diag
        cases = {c.name: c for c in m.CASES}
        def read(name):
            return json.loads((m.DIR / f"R2.5-{name}.json").read_text(encoding="utf8"))
        yield m, cases, read, diag
    finally:
        sys.path.remove(scripts)


def test_reproduce_frozen_pool(frozen):
    m, _, read, _ = frozen
    assert json.loads(json.dumps(m.offline())) == read("final-pools")


def test_visibility_and_gold_separation(frozen):
    m, cases, read, _ = frozen
    from dataclasses import replace
    for r in read("final-pools"):
        c = cases[r["name"]]
        assert m.payload(c, r) == m.payload(replace(c, required=(), answer="hidden"), r)
        assert set(r["initial"]) <= set(r["raw"])
        assert "REVOKED_CANARY" not in json.dumps([m.payload(c, r), m.material(c, r["raw"])])


def test_results_and_budget(frozen):
    m, cases, read, diag = frozen
    main, extra = read("live"), read("diagnostic")
    pools = {(r["name"],r["arm"]):r for r in read("final-pools")}
    assert len(main) == len(pools) == 80
    assert len(extra) == len(diag.pairs()) == 16
    assert sum(r["attempts"] for r in main+extra) <= 160
    assert {(r["name"],r["arm"]) for r in main} == set(pools)
    for r in main+extra:
        assert "error" not in r
        assert set(r["returned"]) <= set(pools[r["name"],r["arm"]]["raw"])
    for arm, n in zip(m.ARMS, (12,9,12,9,12)):
        assert sum(m.score(pools[r["name"],arm],r)["supported"]
                   for r in main if r["arm"] == arm) == n


def test_paired_diagnostic_changes_one_field_group(frozen):
    m, cases, read, diag = frozen
    pools = {(r["name"],r["arm"]):r for r in read("final-pools")}
    for (case, row, kind, changes), saved in zip(diag.pairs(),read("diagnostic")):
        assert (case.name,row["arm"],kind) == (saved["name"],saved["arm"],saved["diagnostic"])
        original = pools[case.name,row["arm"]]
        if kind == "hide-binding":
            assert row == original and changes == {"binding":"","trust":"none"}
        else:
            assert not changes and row["raw"] == original["raw"]
