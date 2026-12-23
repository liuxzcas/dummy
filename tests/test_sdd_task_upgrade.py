"""Synthetic pre-Q07 task schema migration; no claim of execution rollback."""
import sqlite3
import pytest
from test_runtime_recovery import agent
from session_store import SessionStore


@pytest.mark.parametrize("pending", [False, True])
def test_task_assets_survive_generation_migration(tmp_path, monkeypatch, pending):
    target = tmp_path / "observed.txt"
    target.write_text("original observation", encoding="utf-8")
    a = agent(tmp_path, monkeypatch, [("read_file", {"path": str(target)})])
    a.task_command("/task set First task")
    a.chat("Read the target file")
    store, sid = a.session_store, a.current_session_id
    first = store.runtime_snapshot(sid)["task"]
    a.task_command("/task preview on")
    a.task_command("/task new Second task")
    a.task_command("/task revise Revised second task")
    task = store.runtime_snapshot(sid)["task"]
    token = store.prepare_attempt(sid, a._session_owner, "read_file", "migration-call",
                                  task_ref=store.task_ref(task))
    assert token
    if not pending:
        store.save_history(sid, a.history, owner=a._session_owner, settled=[token])
    a.task_command("/task preview on")
    store.set_control(sid, a._session_owner, "pause")
    tables = ("foreground_tasks", "suspended_tasks", "task_files", "messages", "runtime_attempts")
    def rows(conn):
        return {name: conn.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall() for name in tables}
    with store._connect() as conn, conn:
        before = rows(conn)
        assert before["task_files"] and before["suspended_tasks"]
        conn.execute("ALTER TABLE sessions DROP COLUMN control_generation")
    with sqlite3.connect(store.db_path) as conn, sqlite3.connect(tmp_path / "before-upgrade.db") as backup:
        conn.backup(backup)
    reopened = SessionStore(store.db_path)
    snap = reopened.runtime_snapshot(sid)
    assert snap["control_generation"] == 0 and snap["state"] == "paused"
    assert snap["task"]["preview"] and snap["task"]["goal"] == "Revised second task"
    assert bool(snap["pending"]) == pending
    with reopened._connect() as conn:
        assert rows(conn) == before
    again = SessionStore(store.db_path)
    assert again.runtime_snapshot(sid) == snap
    with again._connect() as conn:
        assert rows(conn) == before
    # A new owner can inspect assets without executing or clearing an unknown attempt.
    assert again.acquire_session_lock(sid, "new-owner", force=True)[0]
    current = again.runtime_snapshot(sid)
    assert current["control_generation"] == 1 and current["state"] == "paused"
    assert current["task"] == snap["task"] and current["pending"] == snap["pending"]
    assert again.prepare_attempt(sid, "new-owner", "write_file", "forbidden",
                                 task_ref=again.task_ref(current["task"]), expected_generation=0) is None
    assert target.read_text(encoding="utf-8") == "original observation"
    assert a.llm.main_calls > 0
