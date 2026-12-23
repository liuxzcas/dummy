"""Extraction must not adopt candidates based on a changed memory catalogue."""
import json
from types import SimpleNamespace

import pytest
from memory import MemoryExtractor
from session_store import SessionStore


@pytest.mark.parametrize("change", ["none", "hits", "rewrite", "roundtrip", "archive", "delete", "add", "read_failure"])
def test_catalogue_changes_reject_entire_batch(tmp_path, monkeypatch, change):
    store = SessionStore(str(tmp_path / "sources.db"))
    sid = store.create_session()
    mid = store.add_memory(sid, "original source")
    after_change = {}
    def respond(**kwargs):
        assert "original source" in str(kwargs["messages"])
        if change in ("rewrite", "roundtrip"):
            store.write_memory(sid, "changed source", replace_id=mid)
            if change == "roundtrip":
                store.write_memory(sid, "original source", replace_id=mid)
        elif change == "archive":
            store.govern_archive(mid)
        elif change == "delete":
            store.delete_memory(mid)
        elif change == "add":
            store.add_memory(sid, "concurrent addition")
        elif change == "hits":
            store.increment_memory_hits([mid])
        after_change["rows"] = store.list_memories()
        with store._connect() as conn:
            after_change["counts"] = [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                                      for t in ("events", "evidence", "memory_versions")]
        if change == "read_failure":
            def fail(**kw):
                raise RuntimeError("source unavailable")
            monkeypatch.setattr(store, "list_memories", fail)
        return SimpleNamespace(content=json.dumps([
            dict(fact="candidate one", source="model_inferred"),
            dict(fact="candidate two", source="model_inferred")]))
    extractor = MemoryExtractor(SimpleNamespace(chat=respond), store, str(tmp_path / "extract.jsonl"))
    counts = extractor.extract_from_history([
        dict(role="user", content="Tell me about this"),
        dict(role="assistant", content="candidate one and candidate two")], sid)
    if change in ("none", "hits"):
        assert counts == (2, 0)
    else:
        assert counts == (0, 0)
        monkeypatch.undo()
        assert store.list_memories() == after_change["rows"]
        with store._connect() as conn:
            assert [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                    for t in ("events", "evidence", "memory_versions")] == after_change["counts"]
        assert len(extractor.last_decisions) == 2
        assert all(d["reason"] == ("batch_rollback" if change == "read_failure" else "sources_invalidated")
                   for d in extractor.last_decisions)


def test_catalogue_revoked_before_send_does_not_call_model(tmp_path, monkeypatch):
    store = SessionStore(str(tmp_path / "before.db"))
    sid = store.create_session()
    mid = store.add_memory(sid, "revoked source")
    original = store.list_memories
    first = True
    def list_then_revoke(**kwargs):
        nonlocal first
        rows = original(**kwargs)
        if first:
            first = False
            store.govern_archive(mid)
        return rows
    monkeypatch.setattr(store, "list_memories", list_then_revoke)
    calls = []
    extractor = MemoryExtractor(SimpleNamespace(chat=lambda **kwargs: calls.append(kwargs)),
                                store, str(tmp_path / "extract.jsonl"))
    assert extractor.extract_from_history([
        dict(role="user", content="remember this"),
        dict(role="assistant", content="understood")], sid) == (0, 0)
    assert calls == []
