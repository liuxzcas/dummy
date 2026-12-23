"""V07: real file effect survives failed history/FTS settlement."""
import pytest
from test_runtime_recovery import agent, release


def test_file_effect_survives_settlement_failure_without_replay(tmp_path, monkeypatch):
    target = tmp_path / "effect.txt"
    target.write_text("before", encoding="utf-8")
    a = agent(tmp_path, monkeypatch, [("write_file", {"path": str(target), "content": "after"})])
    store = a.session_store
    dispatch = a.tools.dispatch
    snapshots = {}
    def dispatch_then_fail_index(*args, **kwargs):
        result = dispatch(*args, **kwargs)
        assert target.read_text(encoding="utf-8") == "after"
        snapshots["history"] = store.load_history(a.current_session_id)
        snapshots["pending"] = store.runtime_snapshot(a.current_session_id)["pending"]
        def fail(*args, **kwargs):
            raise RuntimeError("V07 index commit failed")
        monkeypatch.setattr(store, "_sync_fts_for_session", fail)
        return result
    monkeypatch.setattr(a.tools, "dispatch", dispatch_then_fail_index)
    with pytest.raises(RuntimeError, match="V07 index commit failed"):
        a.chat("Write after to the specified file")
    sid = a.current_session_id
    assert len(snapshots["pending"]) == 1
    assert store.load_history(sid) == snapshots["history"]
    assert store.runtime_snapshot(sid)["pending"] == snapshots["pending"]
    assert target.read_text(encoding="utf-8") == "after"
    release(a)
    b = agent(tmp_path, monkeypatch)
    assert b.resume_session(sid)
    monkeypatch.setattr(b.tools, "dispatch", lambda *a, **k: pytest.fail("replayed"))
    result = b.chat("continue")
    assert b.llm.main_calls == 0
    assert "/resolve " + snapshots["pending"][0][0] in result
    assert target.read_text(encoding="utf-8") == "after"
    assert b.session_store.runtime_snapshot(sid)["pending"] == snapshots["pending"]

@pytest.mark.parametrize("lose_commit", [False, True])
def test_real_file_normal_and_unknown_recovery_chain(tmp_path, monkeypatch, lose_commit):
    target = tmp_path / "chain.txt"
    target.write_text("initial", encoding="utf-8")
    a = agent(tmp_path, monkeypatch, [("write_file", {"path": str(target), "content": "first-effect"})])
    effects = []
    dispatch = a.tools.dispatch
    sync = a.session_store._sync_fts_for_session
    def observed_dispatch(name, args):
        result = dispatch(name, args)
        effects.append(name)
        assert target.read_text(encoding="utf-8") == "first-effect"
        if lose_commit:
            def fail(*args, **kwargs):
                raise RuntimeError("lost history commit")
            monkeypatch.setattr(a.session_store, "_sync_fts_for_session", fail)
        return result
    monkeypatch.setattr(a.tools, "dispatch", observed_dispatch)
    if lose_commit:
        with pytest.raises(RuntimeError, match="lost history commit"):
            a.chat("Write the first effect once")
    else:
        a.chat("Write the first effect once")
    assert effects == ["write_file"]
    sid = a.current_session_id
    pending = a.session_store.runtime_snapshot(sid)["pending"]
    assert bool(pending) == lose_commit
    monkeypatch.setattr(a.session_store, "_sync_fts_for_session", sync)
    if lose_commit:
        import sqlite3
        a.control_session("pause")
        preserved = a.session_store.load_history(sid)
        with sqlite3.connect(a.session_store.db_path) as conn, sqlite3.connect(tmp_path / "stopped.db") as backup:
            conn.backup(backup)
        from session_store import SessionStore
        stopped = SessionStore(str(tmp_path / "stopped.db"))
        assert stopped.load_history(sid) == preserved
        assert stopped.runtime_snapshot(sid)["state"] == "paused"
        assert stopped.runtime_snapshot(sid)["pending"] == pending
    release(a)
    b = agent(tmp_path, monkeypatch, [
        ("read_file", {"path": str(target)}),
        ("write_file", {"path": str(target), "content": "second-effect"})])
    assert b.resume_session(sid)
    calls = []
    dispatch_b = b.tools.dispatch
    def observed_fresh(name, args):
        calls.append(name)
        return dispatch_b(name, args)
    monkeypatch.setattr(b.tools, "dispatch", observed_fresh)
    if lose_commit:
        assert b.session_store.runtime_snapshot(sid)["state"] == "paused"
        b.chat("do not execute while paused")
        assert not calls and b.llm.main_calls == 0
        b.control_session("continue")
        assert not calls and b.llm.main_calls == 0
        assert b.session_store.runtime_snapshot(sid)["pending"] == pending
        assert target.read_text(encoding="utf-8") == "first-effect"
        response = b.chat("continue")
        assert "/resolve " + pending[0][0] in response
        assert not calls and b.llm.main_calls == 0
        for _ in range(2):
            b.control_session("resolve " + pending[0][0])
            assert not calls and b.llm.main_calls == 0
            assert target.read_text(encoding="utf-8") == "first-effect"
        assert not b.session_store.runtime_snapshot(sid)["pending"]
    b.chat("Read the current file, then explicitly write the second effect once")
    assert calls == ["read_file", "write_file"]
    assert target.read_text(encoding="utf-8") == "second-effect"
    assert not b.session_store.runtime_snapshot(sid)["pending"]
    history = b.session_store.load_history(sid)
    assert any(m.get("role") == "tool" and "first-effect" in str(m.get("content")) for m in history)
    assert any(m.get("role") == "tool" and (m.get("_meta") or {}).get("observation") for m in history)
