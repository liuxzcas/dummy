"""R2.4 experiment contracts; production improvements need not reproduce old failures."""
import runpy
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def results():
    study = runpy.run_path(str(Path(__file__).parents[1] / "scripts/evidence_integrity.py"))
    cases = {c.name: c for c in study["CASES"]}
    rows = study["run"]()
    assert len(rows) == len(cases) * 10
    for r in rows:
        assert r["cost"] <= cases[r["case"]].budget
        assert "secret" not in r["actual"]
    return {(r["case"], r["arm"], r["order"]): r for r in rows}


@pytest.mark.parametrize("order", ["forward", "reverse"])
def test_scoped_preserves_alternatives_and_legitimate_sets(results, order):
    for name in ("timezone", "quantity", "units", "negation", "window"):
        r = results[name, "F", order]
        assert r["complete"] and r["status"] == "review"
    for name in ("multivalue", "exact-copy", "same-text-scope", "first-other"):
        r = results[name, "F", order]
        assert r["complete"] and r["status"] == "records"


@pytest.mark.parametrize("order", ["forward", "reverse"])
def test_missing_scope_budget_or_weak_evidence(results, order):
    for name in ("weak-counter", "item-limit", "tiny", "budget"):
        r = results[name, "F", order]
        assert r["status"] == "incomplete" and not r["picked"]
    assert results["missing-binding", "F", order]["status"] == "clarify"
    assert results["unavailable", "F", order]["status"] == "empty"


def test_scope_is_not_a_gold_label(results):
    # Deliberately supply a valid but wrong object. The algorithm must not read want.
    r = results["wrong-binding", "F", "forward"]
    assert r["actual"] == ["German"] and not r["complete"]
    assert not results["cross-language", "F", "forward"]["picked"]
