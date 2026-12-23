"""Explicit close, cancellation and persistent nested return paths."""
import pytest
from test_runtime_m6 import start
from test_task_goal import snapshot

pytestmark = pytest.mark.core


def restart(a, start):
    sid = a.current_session_id
    a.session_store.release_session_lock(sid, a._session_owner)
    b = start()
    assert b.resume_session(sid)
    return b


def test_close_chain_and_restart(start):
    a = start()
    for line in ("/task set A", "/task new B", "/task new C"):
        a.task_command(line)
    a.chat("private C773")
    c = snapshot(a)
    b = restart(a, start)
    assert "已完成" in b.task_command("/task done")
    assert snapshot(b)["goal"] == "B" and "C773" not in str(b.history)
    assert "已取消" in b.task_command("/task cancel")
    assert snapshot(b)["goal"] == "A"
    assert "已完成" in b.task_command("/task done")
    assert snapshot(b) is None and b.llm.main_calls == 0
    d = restart(b, start)
    assert not d.session_store.suspended_tasks(d.current_session_id)
    assert "已完成" in d.task_command("/task history")
    assert "已取消" in d.task_command("/task history")
    d.task_command("/task switch " + c["id"])
    assert not snapshot(d)
    assert d.session_store.runtime_snapshot(d.current_session_id)["state"] == "ready"


@pytest.mark.parametrize("command", ["back", "switch"])
def test_clear_does_not_strand_tasks(start, command):
    a = start()
    a.task_command("/task set A")
    tid = snapshot(a)["id"]
    a.task_command("/task new B")
    a.chat("B private")
    a.task_command("/task clear")
    b = restart(a, start)
    b.task_command("/task " + command + (" " + tid if command == "switch" else ""))
    assert snapshot(b)["id"] == tid and "B private" not in str(b.history)
    assert not b.session_store.suspended_tasks(b.current_session_id)


def test_pending_cannot_be_closed(start):
    a = start()
    a.task_command("/task set A")
    original = snapshot(a)
    s = a.session_store
    assert s.prepare_attempt(a.current_session_id, a._session_owner, "terminal", "call",
                             task_ref=s.task_ref(original))
    for cmd in ("/task done", "/task cancel"):
        assert "未决" in a.task_command(cmd)
        assert snapshot(a) == original


def test_b2_control_sequence_without_model_requests(start):
    a = start()
    ids = {}
    for name in "DEF":
        a.task_command("/task " + ("set " if name == "D" else "new ") + name)
        ids[name] = snapshot(a)["id"]
    for name in "ED":
        a.task_command("/task back")
        assert snapshot(a)["id"] == ids[name]
    a.task_command("/task clear")
    assert snapshot(a) is None
    for name in "EFE":
        a.task_command("/task switch " + ids[name])
        assert snapshot(a)["id"] == ids[name]
    current = snapshot(a)
    suspended = a.session_store.suspended_tasks(a.current_session_id)
    path = a.session_store.return_path(a.current_session_id)
    history = list(a.history)
    for invalid in ("invalid-task-id", ids["D"]):
        assert "请用 /task list" in a.task_command("/task switch " + invalid)
        assert snapshot(a) == current
        assert a.session_store.suspended_tasks(a.current_session_id) == suspended
        assert a.session_store.return_path(a.current_session_id) == path
        assert a.history == history
    assert a.llm.main_calls == 0


def test_clear_keeps_conversation_after_restart_but_not_task_identity(start):
    a = start()
    a.task_command("/task set E")
    tid = snapshot(a)["id"]
    a.chat("retained E conversation")
    a.task_command("/task clear")
    b = restart(a, start)
    assert snapshot(b) is None
    assert "retained E conversation" in str(b.history)
    b.task_command("/task switch " + tid)
    assert snapshot(b) is None
    assert "retained E conversation" in str(b.history)


def test_explicit_jump_parks_skipped_tasks(start):
    a = start()
    ids = {}
    for name in "ABC":
        a.task_command("/task " + ("set " if name == "A" else "new ") + name)
        ids[name] = snapshot(a)["id"]
    a.task_command("/task switch " + ids["A"])
    assert not a.session_store.return_path(a.current_session_id)
    a.task_command("/task done")
    assert snapshot(a) is None
    a.task_command("/task switch " + ids["B"])
    assert snapshot(a)["goal"] == "B"
    a.task_command("/task switch " + ids["C"])
    a.task_command("/task back")
    assert snapshot(a)["goal"] == "B"


def test_legacy_tasks_have_no_invented_order(start):
    a = start()
    for cmd in ("/task set A", "/task new B", "/task new C"):
        a.task_command(cmd)
    with a.session_store._connect() as conn, conn:
        conn.execute("UPDATE suspended_tasks SET return_depth=NULL")
    assert "/task list" in a.task_command("/task back")
    assert snapshot(a)["goal"] == "C"
    a.task_command("/task done")
    assert snapshot(a) is None
    assert len(a.session_store.suspended_tasks(a.current_session_id)) == 2


def test_close_rollback_keeps_goal_and_transcript(start, monkeypatch):
    a = start()
    a.task_command("/task set A")
    a.task_command("/task new B")
    a.chat("keep B")
    def fail(*_):
        raise RuntimeError("failed")
    monkeypatch.setattr(a.session_store, "_sync_fts_for_session", fail)
    with pytest.raises(RuntimeError, match="failed"):
        a.task_command("/task done")
    assert snapshot(a)["goal"] == "B" and "keep B" in str(a.history)
    assert not a.session_store.task_history(a.current_session_id)
