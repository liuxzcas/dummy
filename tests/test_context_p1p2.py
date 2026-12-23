"""R2.6 C03-C06/C09: real facade and temporary SQLite, no API calls."""
import json
from unittest.mock import Mock

import pytest
from memory import MemoryExtractor
from memory_subsystem import MemoryQuery, MemorySubsystem
from session_store import SessionStore


@pytest.fixture
def store(tmp_path):
    return SessionStore(str(tmp_path / "p1p2.db"))


def extractor(store, facts):
    model = Mock()
    model.chat.return_value.content = json.dumps(facts)
    return MemoryExtractor(model, store, str(store.db_path) + ".log")


@pytest.mark.parametrize("temporary", [True, False, None])
def test_read_policy_cannot_decide_which_claims_survive(store, temporary):
    keep = "Always back up configurations before editing."
    facts = [dict(fact="Check edits", scope="turn"),
             dict(fact="Preview only", scope="turn"),
             dict(fact=keep, scope="durable", user_quote=keep,
                  semantic_type="preference", source="user_said")]
    me = extractor(store, facts)
    msg = dict(role="user", content="What changed? Preview only. " + keep)
    if temporary is not None:
        msg["_meta"] = {"temporary": temporary}
    assert MemorySubsystem(store, me).ingest([msg], "s") == (1, 0)
    m, = store.list_memories()
    assert m["fact"] == keep and m["state"] == "inferred"
    assert store.list_evidence(m["id"])[0]["snippet"] == keep
    assert [x["outcome"] for x in me.last_decisions] == ["rejected", "rejected", "created"]


def test_provenance_and_rollback(store, monkeypatch):
    me = extractor(store, [dict(fact="always", scope="durable",
                                user_quote="not said", source="user_said")])
    assert me.extract_from_history([dict(role="user", content="today")], "s") == (0, 0)
    assert me.last_decisions[0]["outcome"] == "pending"
    me = extractor(store, [dict(fact="one"), dict(fact="two")])
    monkeypatch.setattr(store, "add_evidence", Mock(side_effect=RuntimeError()))
    assert me.extract_from_history([dict(role="user", content="one")], "s") == (0, 0)
    assert not store.list_memories()
    assert [x["outcome"] for x in me.last_decisions] == ["failed", "failed"]


@pytest.mark.parametrize("order", [(3, 9), (9, 3)])
def test_counterevidence_and_cutoff_visible_without_changing_picks(store, order):
    for value in order:
        store.add_memory("s", f"用户的时区是 UTC+{value}", source="user_said")
    facade = MemorySubsystem(store)
    r = facade.retrieve(MemoryQuery("我的时区", include_history=False))
    assert len(r["sel"].picked) == 1
    assert r["coverage"]["memory"]["status"] == "review_group"
    assert r["coverage"]["memory"]["reasons"]["近似重复"] == 1
    assert r["coverage"]["history"]["status"] == "not_requested"
    r = facade.retrieve(MemoryQuery("我的时区", recall_limit=1))
    assert r["coverage"]["memory"]["status"] == "window_incomplete"
    assert "UTC" not in str(r["coverage"])


def test_errors_are_not_empty_results(store, monkeypatch):
    facade = MemorySubsystem(store)
    assert facade.retrieve(MemoryQuery("none"))["coverage"]["memory"]["status"] == "no_match"
    store.add_memory("s", "alpha", source="user_said")
    monkeypatch.setattr(store, "list_evidence", Mock(side_effect=RuntimeError("private")))
    r = facade.retrieve(MemoryQuery("alpha"))
    assert r["coverage"]["memory"]["status"] == "source_error"
    assert r["sel"].picked
    monkeypatch.setattr(store, "search", Mock(side_effect=RuntimeError("private")))
    r = facade.retrieve(MemoryQuery("alpha"))
    assert all(x["status"] == "source_error" for x in r["coverage"].values())
    assert "private" not in str(r["coverage"])


def test_fts_failure_visible_even_with_partial_hits(store):
    store.add_memory("s", "alpha", source="user_said")
    store.ensure_search_index()
    with store._connect() as conn, conn:
        conn.execute("DROP TABLE fts_en")
    r = MemorySubsystem(store).retrieve(MemoryQuery("alpha", include_history=False))
    assert r["sel"].picked
    assert r["coverage"]["memory"]["fts_errors"] == 1
    assert r["coverage"]["memory"]["status"] == "source_error"


def test_evidence_budget_and_history_diagnostics(store):
    store.add_memory("s", "alpha report", source="user_said")
    store.save_history(store.create_session(), [{"role":"user", "content":"alpha history"}])
    r = MemorySubsystem(store).retrieve(MemoryQuery("alpha", budget=2, history_budget=2))
    assert all(channel["status"] == "partial_group" and channel["reasons"]["超预算"]
               for channel in r["coverage"].values())


def test_prior_user_quote_and_uncertain_scope(store):
    fact = "以后请保留原始附件"
    me = extractor(store, [dict(fact=fact, source="user_said", scope="durable", user_quote=fact),
                           dict(fact="仅限这里", scope="uncertain")])
    ms = MemorySubsystem(store, me)
    history = [dict(role="user", content=line, _meta={"turn": "t"})
               for line in [fact, "这次只预览"]]
    assert ms.ingest(history, "s") == (1, 0)
    assert [r["outcome"] for r in ms.last_decisions] == ["created", "pending"]
    m, = store.list_memories()
    assert store.list_evidence(m["id"])[0]["snippet"] == fact


def test_mixed_input_via_real_chat(store, tmp_path, monkeypatch):
    import core
    from conftest import ScriptedLLM
    from tools import create_default_registry
    from task_context import ContextNeeds
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    outcomes = []
    for idx, activity in enumerate([True, False]):
        target = SessionStore(str(tmp_path / f"route-{idx}.db"))
        llm = ScriptedLLM()
        a = core.DummyAgent(llm, create_default_registry(), session_store=target)
        a.memory_extractor = extractor(target, [
            dict(fact="只预览", scope="turn"),
            dict(fact="以后先备份", user_quote="以后先备份", source="user_said", scope="durable")])
        monkeypatch.setattr(core.task_context, "needs", lambda text: ContextNeeds(
            activity=activity, memory=not activity, lessons=False, history=False, temporary=activity))
        a.chat("你刚才改了什么？这次只预览。以后先备份")
        assert "temporary" not in a.history[1]["_meta"]
        outcomes.append(([m["fact"] for m in target.list_memories()], a.memory_subsystem.last_decisions))
    assert outcomes[0] == outcomes[1] and outcomes[0][0] == ["以后先备份"]


def test_durable_label_alone_cannot_upgrade_exception(store):
    mid = store.add_memory("s", "默认横排", semantic_type="preference")
    me = extractor(store, [dict(fact="以后都竖排", source="user_said", scope="durable",
                                user_quote="这次用竖排", semantic_type="preference", replace_id=mid)])
    assert me.extract_from_history([dict(role="user", content="这次用竖排")], "s") == (0, 0)
    assert me.last_decisions[0]["outcome"] == "pending"
    assert store.list_memories()[0]["fact"] == "默认横排"


def test_exact_duplicate_does_not_report_conflict(store):
    for _ in range(2):
        store.add_memory("s", "alpha report", source="user_said")
    r = MemorySubsystem(store).retrieve(MemoryQuery("alpha", recall_limit=2))
    assert r["coverage"]["memory"]["status"] == "available"
    assert r["coverage"]["memory"]["missing_evidence"] == 1
    assert not r["coverage"]["memory"]["window_incomplete"]
