from copy import deepcopy
from types import SimpleNamespace

import pytest
import core
from test_context_request import make


@pytest.mark.parametrize("path", ["correction", "tool", "compression"])
@pytest.mark.parametrize("change", ["none", "pause_cycle", "stop", "owner", "session"])
def test_bypass_adoption_binding(tmp_path, monkeypatch, path, change):
    a, _ = make(tmp_path, monkeypatch)
    a._ensure_session()
    a._input_source.busy.begin(a.current_session_id)
    a._context_refs = {}
    a.history.extend([dict(role="user", content="test"),
                      dict(role="assistant", content="previous answer")])
    original = deepcopy(a.history)
    sid, owner = a.current_session_id, a._session_owner
    def mutate():
        if change == "pause_cycle":
            a.session_store.set_control(sid, owner, "pause")
            a.session_store.set_control(sid, owner, "continue")
        elif change == "stop":
            a._input_source.busy.submit("/p")
        elif change == "owner":
            a.session_store.release_session_lock(sid, owner)
        elif change == "session":
            a.current_session_id = a.session_store.create_session()
    def generate(*args):
        mutate()
        return [dict(lesson="candidate", category="general")]
    monkeypatch.setattr(core, "generate_lesson", generate)
    if path == "compression":
        monkeypatch.setattr(a.compressor, "should_compress", lambda _: True)
        def compress(history):
            history.append(dict(role="assistant", content="summary-candidate"))
            mutate()
            return SimpleNamespace(success=True, history=history, folded_originals=[])
        monkeypatch.setattr(a.compressor, "compress", compress)
        monkeypatch.setattr(a, "_log_compression_event", lambda *args, **kw: None)
        a._maybe_compress()
        assert (a.history != original) == (change == "none")
        assert ("summary-candidate" in str(a.session_store.load_history(sid))) == (change == "none")
    else:
        if path == "correction":
            a._learn_from_correction("你错了，应该使用 pytest")
        else:
            a._tool_error_reflections = 0
            a._learn_from_tool_error("terminal", "[错误] failed")
        assert len(a.session_store.list_lessons()) == (1 if change == "none" else 0)

@pytest.mark.parametrize("change", ["none", "pause_cycle", "stop", "owner", "session", "transaction_entry"])
def test_memory_ingest_binding(tmp_path, monkeypatch, change):
    import json
    from contextlib import contextmanager
    a, _ = make(tmp_path, monkeypatch)
    a._ensure_session()
    a._input_source.busy.begin(a.current_session_id)
    a._context_refs = {}
    a.history.extend([dict(role="user", content="I use Python"),
                      dict(role="assistant", content="Understood")])
    sid, owner = a.current_session_id, a._session_owner
    def pause_cycle():
        a.session_store.set_control(sid, owner, "pause")
        a.session_store.set_control(sid, owner, "continue")
    def respond(**kwargs):
        if change == "pause_cycle":
            pause_cycle()
        elif change == "stop":
            a._input_source.busy.submit("/p")
        elif change == "owner":
            a.session_store.release_session_lock(sid, owner)
        elif change == "session":
            a.current_session_id = a.session_store.create_session()
        return SimpleNamespace(content=json.dumps([
            dict(fact="I use Python", source="user_said", category="general")]))
    monkeypatch.setattr(a.llm, "chat", respond)
    if change == "transaction_entry":
        transaction = a.session_store.memory_transaction
        @contextmanager
        def interrupted_transaction():
            pause_cycle()
            with transaction() as conn:
                yield conn
        monkeypatch.setattr(a.session_store, "memory_transaction", interrupted_transaction)
    a._extract_memories()
    assert len(a.session_store.list_memories()) == (1 if change == "none" else 0)
    if change != "none":
        with a.session_store._connect() as conn:
            for table in ("events", "evidence", "memory_versions"):
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert all(d["reason"] == "binding_invalidated" for d in a.memory_extractor.last_decisions)

@pytest.mark.parametrize("write", ["lesson", "history"])
def test_bound_write_rejects_control_cycle(tmp_path, write):
    from session_store import SessionStore
    store = SessionStore(str(tmp_path / "bound.db"))
    sid = store.create_session()
    store.acquire_session_lock(sid, "owner")
    snap = store.runtime_snapshot(sid)
    store.set_control(sid, "owner", "pause")
    store.set_control(sid, "owner", "continue")
    with pytest.raises(RuntimeError, match="binding invalidated"):
        if write == "lesson":
            store.add_lesson(sid, "stale lesson", expected_binding=snap)
        else:
            store.save_history(sid, [dict(role="user", content="stale summary")], owner="owner", expected_binding=snap)
    assert not store.list_lessons() and not store.load_history(sid)


@pytest.mark.parametrize("failure", [False, True])
def test_compression_history_and_archive_commit_together(tmp_path, monkeypatch, failure):
    a, _ = make(tmp_path, monkeypatch)
    a._ensure_session()
    a._context_refs = {}
    a.history.extend([dict(role="user", content="original request"),
                      dict(role="assistant", content="original answer")])
    a._persist_history()
    original = deepcopy(a.history)
    summary = [original[0], dict(role="assistant", content="summary")]
    monkeypatch.setattr(a.compressor, "should_compress", lambda _: True)
    monkeypatch.setattr(a.compressor, "compress", lambda _: SimpleNamespace(
        success=True, history=summary, folded_originals=[dict(tool_call_id="call", content="original tool body")]))
    monkeypatch.setattr(a, "_log_compression_event", lambda *args, **kw: None)
    if failure:
        with a.session_store._connect() as c, c:
            c.execute("CREATE TRIGGER reject_archive BEFORE INSERT ON tool_result_archive "
                      "BEGIN SELECT RAISE(ABORT, 'archive unavailable'); END")
    a._maybe_compress()
    assert a.history == (original if failure else summary)
    assert a.session_store.load_history(a.current_session_id) == a.history
    assert a.session_store.get_archived_tool_result(a.current_session_id, "call") == (
        None if failure else "original tool body")
    with a.session_store._connect() as c:
        rows = c.execute("SELECT content FROM fts_en WHERE session_id=? AND source='message'",
                         (a.current_session_id,)).fetchall()
    contents = str(rows)
    assert ("original answer" in contents) == failure
    assert ("summary" in contents) != failure
