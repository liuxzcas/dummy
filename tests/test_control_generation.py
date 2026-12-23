"""Q07: control history cannot be erased by returning to the same state."""
import sqlite3
import pytest
from session_store import SessionStore, INTERRUPTED_TEXT
from test_context_request import make


def owned(tmp_path):
    store = SessionStore(str(tmp_path / "generation.db"))
    sid = store.create_session()
    store.acquire_session_lock(sid, "owner")
    return store, sid


def test_control_and_owner_changes_are_monotonic(tmp_path):
    s, sid = owned(tmp_path)
    def gen():
        return s.runtime_snapshot(sid)["control_generation"]
    initial = gen()
    s.set_control(sid, "owner", "pause")
    s.set_control(sid, "owner", "pause")
    assert gen() == initial + 1
    s.set_control(sid, "owner", "continue")
    assert gen() == initial + 2
    assert s.prepare_attempt(sid, "owner", "terminal", "old", expected_generation=initial) is None
    assert s.release_session_lock(sid, "wrong") is False
    assert gen() == initial + 2
    s.release_session_lock(sid, "owner")
    s.acquire_session_lock(sid, "owner")
    assert gen() == initial + 4
    s.acquire_session_lock(sid, "owner")
    assert gen() == initial + 4


def test_control_failure_rolls_back_generation(tmp_path):
    s, sid = owned(tmp_path)
    before = s.runtime_snapshot(sid)
    with s._connect() as c, c:
        c.execute("CREATE TRIGGER reject_control BEFORE UPDATE OF control_state ON sessions "
                  "BEGIN SELECT RAISE(ABORT, 'injected'); END")
    with pytest.raises(sqlite3.IntegrityError):
        s.set_control(sid, "owner", "pause")
    assert s.runtime_snapshot(sid) == before


def test_old_schema_migration_preserves_pending_and_is_idempotent(tmp_path):
    s, sid = owned(tmp_path)
    token = s.prepare_attempt(sid, "owner", "terminal", "call")
    with s._connect() as c, c:
        c.execute("ALTER TABLE sessions DROP COLUMN control_generation")
    reopened = SessionStore(s.db_path)
    assert reopened.runtime_snapshot(sid)["control_generation"] == 0
    reopened.set_control(sid, "owner", "pause")
    again = SessionStore(s.db_path)
    snap = again.runtime_snapshot(sid)
    assert snap["control_generation"] == 1 and snap["state"] == "paused"
    assert snap["pending"][0][0] == token


def test_overflow_does_not_change_state_or_owner(tmp_path):
    s, sid = owned(tmp_path)
    with s._connect() as c, c:
        c.execute("UPDATE sessions SET control_generation=? WHERE id=?", (2**63 - 1, sid))
    before = s.runtime_snapshot(sid)
    with pytest.raises(RuntimeError):
        s.set_control(sid, "owner", "pause")
    with pytest.raises(RuntimeError):
        s.release_session_lock(sid, "owner")
    assert s.runtime_snapshot(sid) == before


@pytest.mark.parametrize("path", ["main", "budget", "preview"])
def test_pause_continue_rejects_old_answer_on_all_answer_paths(tmp_path, monkeypatch, path):
    a, _ = make(tmp_path, monkeypatch)
    a.chat("initialize")
    busy = a._input_source.busy
    busy.begin(a._inbox_key())
    import context_lookup
    a._lookup = context_lookup.Lookup("question")
    a._request_sections = {}
    original = a.llm.chat
    def change(**kwargs):
        result = original(**kwargs)
        a.session_store.set_control(a.current_session_id, a._session_owner, "pause")
        a.session_store.set_control(a.current_session_id, a._session_owner, "continue")
        return result
    monkeypatch.setattr(a.llm, "chat", change)
    if path == "main":
        answer = a.chat("question")
    elif path == "budget":
        answer = a._finalize_after_budget_exhausted()
    else:
        answer = a._finish_preview([])
    assert answer == INTERRUPTED_TEXT


def test_stale_lock_cleanup_invalidates_generation(tmp_path, monkeypatch):
    import stale_locks
    s, sid = owned(tmp_path)
    before = s.runtime_snapshot(sid)["control_generation"]
    monkeypatch.setattr(stale_locks, "is_alive", lambda owner: False)
    assert len(stale_locks.clean_stale_locks(s)) == 1
    snap = s.runtime_snapshot(sid)
    assert snap["owner"] is None and snap["control_generation"] == before + 1


def test_local_stop_cannot_be_undone_by_input_redirect(tmp_path, monkeypatch):
    a, _ = make(tmp_path, monkeypatch)
    original = a.llm.chat
    def stop(**kwargs):
        result = original(**kwargs)
        if kwargs.get("tools"):
            a._input_source.busy.submit("/p")
            a._input_source.busy.redirect()
        return result
    monkeypatch.setattr(a.llm, "chat", stop)
    assert a.chat("question") == INTERRUPTED_TEXT


def test_generation_change_after_prepare_blocks_handler(tmp_path, monkeypatch):
    a, _ = make(tmp_path, monkeypatch, [("terminal", {"command": "echo should-not-run"})])
    original = a.session_store.prepare_attempt
    def change(*args, **kwargs):
        attempt = original(*args, **kwargs)
        a.session_store.set_control(a.current_session_id, a._session_owner, "pause")
        a.session_store.set_control(a.current_session_id, a._session_owner, "continue")
        return attempt
    monkeypatch.setattr(a.session_store, "prepare_attempt", change)
    calls = []
    tool = a.tools._tools["terminal"]
    monkeypatch.setattr(tool, "handler", lambda **kw: calls.append(kw) or "unexpected")
    a.chat("question")
    assert calls == []


def test_generation_migration_failure_retains_old_assets(tmp_path, monkeypatch):
    s, sid = owned(tmp_path)
    s.save_history(sid, [dict(role="user", content="retained")], owner="owner")
    attempt = s.prepare_attempt(sid, "owner", "terminal", "call")
    with s._connect() as c, c:
        c.execute("ALTER TABLE sessions DROP COLUMN control_generation")
    original = SessionStore._add_column_if_missing
    def fail_after_add(self, conn, table, column, ddl):
        original(conn, table, column, ddl)
        if column == "control_generation":
            raise RuntimeError("migration interrupted")
    with monkeypatch.context() as patch:
        patch.setattr(SessionStore, "_add_column_if_missing", fail_after_add)
        with pytest.raises(RuntimeError, match="migration interrupted"):
            SessionStore(s.db_path)
    with s._connect() as c:
        assert "control_generation" not in [r[1] for r in c.execute("PRAGMA table_info(sessions)")]
        assert c.execute("SELECT id FROM runtime_attempts").fetchone()[0] == attempt
    reopened = SessionStore(s.db_path)
    assert reopened.load_history(sid)[0]["content"] == "retained"
    assert reopened.runtime_snapshot(sid)["pending"][0][0] == attempt
