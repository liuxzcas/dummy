"""B02 V01: an input batch is consumed only after its history commits."""
from copy import deepcopy
import pytest
from test_context_request import make
from input_source import BusyInput


def test_failed_batch_keeps_original_scope_and_order():
    busy = BusyInput()
    busy.begin(("session", "old-task"))
    busy.submit("first")
    assert busy.take_notes() == ["first"]
    busy.submit("/status-later")
    busy.begin(("session", "new-task"))
    busy.settle_notes(saved=False)
    assert busy.pending(("session", "old-task")) == ["first", "/status-later"]
    assert busy.pending(("session", "new-task")) == []


def test_finish_retains_unsettled_batch():
    busy = BusyInput()
    busy.begin("s")
    busy.submit("unsaved")
    busy.take_notes()
    assert busy.finish() == 1
    assert busy.pending("s") == ["unsaved"]


@pytest.mark.parametrize("task", [False, True])
def test_failed_revision_rolls_back_history_and_can_be_retried(tmp_path, monkeypatch, task):
    a, _ = make(tmp_path, monkeypatch)
    if task:
        a.task_command("/task set inspect")
    a.chat("start")
    store, sid = a.session_store, a.current_session_id
    snap = store.runtime_snapshot(sid)
    a._task_ref = store.task_ref(snap.get("task"))
    import context_lookup
    a._lookup = context_lookup.Lookup("start")
    busy = a._input_source.busy
    scope = a._inbox_key()
    busy.begin(scope)
    busy.submit("keep this supplement")
    before = deepcopy(a.history)
    persisted = store.load_history(sid)
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("injected transaction failure")
        patch.setattr(store, "_sync_fts_for_session", fail)
        with pytest.raises(OSError):
            a._apply_busy_notes(busy.take_notes())
    assert a.history == before
    assert a._lookup.query == "start"
    assert store.load_history(sid) == persisted
    assert store.runtime_snapshot(sid).get("task") == snap.get("task")
    assert busy.pending(scope) == ["keep this supplement"]
    for text in busy.pending(scope, remove=True):
        busy.submit(text)
    a._apply_busy_notes(busy.take_notes())
    assert busy.finish() == 0
    saved = store.load_history(sid)
    assert sum(m.get("content") == "keep this supplement" for m in saved) == 1
    if task:
        assert store.runtime_snapshot(sid)["task"]["revision"] == snap["task"]["revision"] + 1


@pytest.mark.parametrize("when", ["build", "return"])
def test_persisted_pause_blocks_request_or_late_answer(tmp_path, monkeypatch, when):
    a, _ = make(tmp_path, monkeypatch)
    if when == "build":
        original = a._build_request
        def stop(snapshot):
            request = original(snapshot)
            a.session_store.set_control(a.current_session_id, a._session_owner, "pause")
            return request
        monkeypatch.setattr(a, "_build_request", stop)
    else:
        original = a.llm.chat
        def stop(**kwargs):
            result = original(**kwargs)
            if kwargs.get("tools"):
                a.session_store.set_control(a.current_session_id, a._session_owner, "pause")
            return result
        monkeypatch.setattr(a.llm, "chat", stop)
    from session_store import INTERRUPTED_TEXT
    assert a.chat("start") == INTERRUPTED_TEXT
    assert a.llm.main_calls == (0 if when == "build" else 1)
    assert not any(m.get("content") == "(fake) 结束。" for m in a.history)
