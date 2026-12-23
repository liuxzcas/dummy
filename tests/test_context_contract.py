"""Validate the offline delivery contract without touching the production store."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def contract():
    import runpy
    return runpy.run_path(str(ROOT / "scripts/context_contract.py"))


@pytest.mark.parametrize("change,status", [
    ({"access": False, "truncated": True}, "unavailable"),
    ({"revision_current": False, "exception": True}, "stale"),
    ({"exception": True}, "use_current_instruction"),
    ({"basis": "recent"}, "scope_unresolved"),
    ({"source_ok": False}, "source_error"),
    ({"truncated": True}, "window_incomplete"),
    ({"raw": ()}, "no_match"),
    ({"selected": ()}, "partial_group"),
    ({"raw": (0, 2)}, "review_group"),
    ({"raw": (0, 2), "many": True}, "partial_group"),
])
def test_incomplete_states_never_offer_one_value(contract, change, status):
    params = dict(subjects=("me", "other", "me"), raw=(0, 1), selected=(0, 1),
                  binding="me", basis="verified")
    choice = contract["decide"](contract["Request"](**{**params, **change}))
    assert choice.status == status and not choice.offer


def test_explicit_scope_wins_but_cannot_override_access(contract):
    from dataclasses import replace
    q = contract["Request"](("me", "other"), (0, 1), (0, 1), "other", "verified", "me")
    assert contract["decide"](q).offer == (0,)
    assert not contract["decide"](replace(q, access=False)).offer
    assert contract["decide"](replace(q, explicit="")).offer == (1,)


def test_replay_matches_frozen_observations():
    raw = subprocess.check_output([sys.executable, str(ROOT / "scripts/context_contract.py")])
    obtained = json.loads(raw)
    assert len(obtained) == 32
    assert obtained == json.loads((ROOT / "docs/08-runtime/research/r2.6/R2.6-replay.json").read_text())
