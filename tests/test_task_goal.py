"""Single foreground goal, independent of compressed conversation text."""
import pytest
from test_runtime_m6 import start

pytestmark = pytest.mark.core


def snapshot(a):
    return a.session_store.runtime_snapshot(a.current_session_id)["task"]


def test_goal_survives_history_replacement_and_restart(start):
    a = start()
    assert "Atlas" in a.task_command("/task set Inspect Atlas")
    sid = a.current_session_id
    first = snapshot(a)
    assert first["revision"] == 1 and not a.llm.main_calls
    a.chat("status?")
    assert snapshot(a) == first
    a.task_command("/task revise Preview Atlas only")
    revised = snapshot(a)
    assert revised["id"] == first["id"] and revised["revision"] == 2
    a.history = a.history[:1]
    a._persist_history()
    a.session_store.release_session_lock(sid, a._session_owner)
    b = start()
    assert b.resume_session(sid)
    assert b.llm.main_calls == 0 and "Preview Atlas only" in b.recovery_status()
    assert snapshot(b) == revised
    b.chat("continue")
    requests = [ms for ms in b.llm.seen_messages if "Preview Atlas only" in str(ms)]
    req, = requests
    assert "Preview Atlas only" in req[-1]["content"]
    assert "Inspect Atlas" not in str(req) and "Preview Atlas only" not in req[0]["content"]
    assert "Preview Atlas only" not in str(b.session_store.load_history(sid))


def test_late_action_does_not_run_after_revision(start):
    a = start(("terminal", {"command": "echo stale"}))
    a.task_command("/task set change file")
    chat = a.llm.chat
    def revise(**kw):
        result = chat(**kw)
        if kw.get("tools"):
            a.task_command("/task revise preview only")
        return result
    a.llm.chat = revise
    a.tools.dispatch = lambda *_: pytest.fail("late action")
    a.chat("go")
    assert snapshot(a)["goal"] == "preview only"
    assert not a.session_store.runtime_snapshot(a.current_session_id)["pending"]


def test_busy_supplement_retains_original_goal(start):
    a = start()
    a.task_command("/task set Inspect Atlas")
    chat = a.llm.chat
    def revise(**kw):
        result = chat(**kw)
        if a.llm.main_calls == 1 and kw.get("tools"):
            a._input_source.busy.submit("Only show differences")
        return result
    a.llm.chat = revise
    a.chat("go")
    task = snapshot(a)
    assert task["revision"] == 2 and task["goal"] == "Inspect Atlas"
    assert task["notes"] == ["Only show differences"]
    assert "Only show differences" in a.task_command("/task")
    a.task_command("/task revise Inspect Boreal")
    assert snapshot(a)["notes"] == []
    a.task_command("/task clear")
    assert snapshot(a) is None
    a.task_command("/task set New goal")
    assert snapshot(a)["id"] != task["id"]
    a.reset()
    assert snapshot(a) is None


def test_confirming_stale_proposal_cannot_commit(start, monkeypatch):
    import core
    a = start(("sample_action", {}))
    a.autopilot = False
    a.task_command("/task set Apply")
    approved = []
    def confirm(*_):
        a.task_command("/task revise Preview")
        return "y"
    def apply(_confirm):
        if _confirm("apply?") == "y":
            approved.append(1)
        return "ok"
    monkeypatch.setattr(core, "read_plain", confirm)
    a.tools.register("sample_action", "test", {}, apply, confirm=True)
    a.tool_definitions = a.tools.get_tool_definitions()
    a.chat("go")
    assert not approved and snapshot(a)["revision"] == 2
    assert not a.session_store.runtime_snapshot(a.current_session_id)["pending"]


def test_pending_attempt_keeps_original_task_and_revision(start):
    a = start(("terminal", {"command": "echo fixture"}))
    a.task_command("/task set A")
    task = snapshot(a)
    def lost(*_):
        raise RuntimeError("lost")
    a.tools.dispatch = lost
    with pytest.raises(RuntimeError, match="lost"):
        a.chat("go")
    a.task_command("/task revise A preview")
    a.task_command("/task clear")
    sid = a.current_session_id
    assert a.session_store.runtime_snapshot(sid)["pending"]
    with a.session_store._connect() as conn:
        row = conn.execute("SELECT task_id, task_revision FROM runtime_attempts WHERE session_id=?",
                           (sid,)).fetchone()
    assert row == (task["id"], 1)


@pytest.mark.parametrize("archive", [True, False])
def test_goal_follows_session_lifecycle(start, tmp_path, archive):
    from contextlib import closing
    import retention
    import sqlite3
    a = start()
    a.task_command("/task set Atlas")
    sid, store = a.current_session_id, a.session_store
    store.release_session_lock(sid, a._session_owner)
    if archive:
        path = retention.archive_sessions(store, [sid], str(tmp_path / "archive"))
        with closing(sqlite3.connect(path)) as conn:
            assert conn.execute("SELECT goal FROM foreground_tasks").fetchall() == [("Atlas",)]
    else:
        assert store.delete_session(sid)
    with store._connect() as conn:
        assert not conn.execute("SELECT 1 FROM foreground_tasks").fetchall()


def test_task_mutations_require_current_revision_and_owner(start):
    a = start()
    a.task_command("/task set Atlas")
    sid, store = a.current_session_id, a.session_store
    old = store.task_ref(snapshot(a))
    a.task_command("/task revise Boreal")
    with pytest.raises(ValueError):
        store.update_task(sid, a._session_owner, "revise", "stale", old)
    assert store.prepare_attempt(sid, a._session_owner, "terminal", "old", task_ref=old) is None
    store.release_session_lock(sid, a._session_owner)
    with pytest.raises(RuntimeError):
        a.task_command("/task clear")
    assert snapshot(a)["goal"] == "Boreal"
