"""V02 accepted input survives lost feedback; held input retains task scope."""
import pytest
from test_context_request import make
from test_runtime_recovery import release


def test_committed_supplement_survives_lost_feedback(tmp_path, monkeypatch):
    a, _ = make(tmp_path, monkeypatch)
    a.task_command("/task set Original task")
    store, sid = a.session_store, a.current_session_id
    before = store.runtime_snapshot(sid)["task"]
    note = "accepted supplement marker"
    chat = a.llm.chat
    def receive(**kwargs):
        result = chat(**kwargs)
        if kwargs.get("tools"):
            a._input_source.busy.submit(note)
        return result
    monkeypatch.setattr(a.llm, "chat", receive)
    apply = a._apply_busy_notes
    def lose_feedback(notes):
        apply(notes)
        raise RuntimeError("post-commit feedback lost")
    monkeypatch.setattr(a, "_apply_busy_notes", lose_feedback)
    with pytest.raises(RuntimeError, match="post-commit feedback lost"):
        a.chat("start")
    task = store.runtime_snapshot(sid)["task"]
    assert task["id"] == before["id"] and task["revision"] == before["revision"] + 1
    assert task["notes"] == [note]
    assert a._input_source.busy.pending((sid, task["id"])) == []
    assert sum(m.get("content") == note for m in store.load_history(sid)) == 1
    release(a)
    b, _ = make(tmp_path, monkeypatch)
    assert b.resume_session(sid)
    assert b.llm.main_calls == 0
    assert b.session_store.runtime_snapshot(sid)["task"]["notes"] == [note]
    assert note in b.task_command("/task")
    assert sum(m.get("content") == note for m in b.history) == 1


def test_stopped_supplement_stays_with_original_task(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch)
    a.task_command("/task set Task A")
    sid = a.current_session_id
    first = a.session_store.runtime_snapshot(sid)["task"]
    note = "task-A-held-note"
    chat = a.llm.chat
    def stop(**kwargs):
        result = chat(**kwargs)
        if kwargs.get("tools"):
            a._input_source.busy.submit(note)
            a._input_source.busy.submit("/p")
        return result
    with monkeypatch.context() as patch:
        patch.setattr(a.llm, "chat", stop)
        a.chat("start A")
    assert a.pending_input() == [note]
    a.task_command("/task new Task B")
    second = a.session_store.runtime_snapshot(sid)["task"]
    assert second["id"] != first["id"]
    assert not a.pending_input()
    sent.clear()
    a.chat("work on B")
    assert note not in str(sent)
    assert note not in str(a.session_store.load_history(sid))
    assert a.session_store.runtime_snapshot(sid)["task"]["notes"] == []
    a.task_command("/task switch " + first["id"])
    assert a.pending_input() == [note]
    # Explicit delivery uses the original task; no automatic cross-task send.
    batch = a.pending_input(remove=True)
    a.chat("\n".join(batch))
    assert sum(m.get("content") == note for m in a.session_store.load_history(sid)) == 1
    assert a.session_store.runtime_snapshot(sid)["task"]["id"] == first["id"]
    assert not a.pending_input()
