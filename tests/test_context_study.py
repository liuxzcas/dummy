"""Experiment integrity only. No network requests."""
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def study():
    return runpy.run_path(str(Path(__file__).parents[1] / "scripts/context_study.py"))


def test_no_gold_or_revoked_data_in_request(study):
    for c in study["CASES"]:
        for arm in ("A", "B", "C", "D", "E", "E+"):
            msg = study["payload"](c, arm)
            assert msg == study["payload"](dict(c, required=[], answer="NEVER_SEND"), arm)
            assert "REVOKED_CANARY" not in str(msg)


def test_conflict_needs_both_records(study):
    case = study["CASES"][21]
    assert study["missing"](case, study["supply"](case, "D")) == ["memory"]
    assert not study["missing"](case, study["supply"](case, "E"))


def test_record_correct_guess_as_unsupported(study):
    client = FakeClient([dict(content="blue.md", tool_calls=None)])
    r = study["measure"](client, study["CASES"][0], "C")
    assert r["correct"] and r["missing"] and not r["lookup"]


class FakeClient:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        msg = SimpleNamespace(**next(self.responses))
        return SimpleNamespace(usage=SimpleNamespace(total_tokens=10), model="stub",
                               choices=[SimpleNamespace(message=msg)])


def test_multiple_sources_and_denied_record(study):
    tool = SimpleNamespace(id="test", model_dump=lambda: {}, function=SimpleNamespace(
        name="lookup", arguments='{"sources":["activity","history","memory"]}'))
    for index in (13, 17):
        case = study["CASES"][index]
        client = FakeClient([dict(content="", tool_calls=[tool]),
                             dict(content=case["answer"], tool_calls=None)])
        r = study["measure"](client, case, "C")
        assert r["attempts"] == 2 and not r["missing"] and r["correct"]
        assert r["lookup"] and not r["exposed"]
