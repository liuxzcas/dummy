"""V05: both commit orders for preparation versus control/task changes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

from session_store import SessionStore
from test_context_request import make


@pytest.mark.parametrize("change", ["pause", "revision"])
@pytest.mark.parametrize("first", ["prepare", "change"])
def test_prepare_and_change_serialize(tmp_path, monkeypatch, change, first):
    a, _ = make(tmp_path, monkeypatch)
    a.task_command("/task set Original")
    sid, owner = a.current_session_id, a._session_owner
    stores = {name: SessionStore(a.session_store.db_path) for name in ("prepare", "change")}
    snapshot = a.session_store.runtime_snapshot(sid)
    ref = a.session_store.task_ref(snapshot["task"])
    locked, competing, release = Event(), Event(), Event()
    second = "change" if first == "prepare" else "prepare"
    original_check = stores[first]._owned_control

    def hold_writer(conn, session, writer):
        state = original_check(conn, session, writer)
        locked.set()
        assert release.wait(5), "first writer was not released"
        return state

    monkeypatch.setattr(stores[first], "_owned_control", hold_writer)
    connect = stores[second]._connect

    @contextmanager
    def observe_competing_writer(*args, **kwargs):
        with connect(*args, **kwargs) as conn:
            conn.set_trace_callback(lambda sql: competing.set() if sql == "BEGIN IMMEDIATE" else None)
            yield conn

    monkeypatch.setattr(stores[second], "_connect", observe_competing_writer)

    def prepare():
        return stores["prepare"].prepare_attempt(
            sid, owner, "read_file", "original-call", task_ref=ref,
            expected_generation=snapshot["control_generation"])

    def mutate():
        if change == "pause":
            return stores["change"].set_control(sid, owner, "pause")
        return stores["change"].update_task(sid, owner, "revise", "Revised", ref)

    actions = {"prepare": prepare, "change": mutate}
    with ThreadPoolExecutor(max_workers=2) as pool:
        ahead = pool.submit(actions[first])
        try:
            assert locked.wait(5), "first writer never acquired its transaction"
            behind = pool.submit(actions[second])
            assert competing.wait(5), "second connection never attempted its transaction"
            assert not behind.done()
        finally:
            release.set()
        results = {first: ahead.result(timeout=10), second: behind.result(timeout=10)}

    current = a.session_store.runtime_snapshot(sid)
    assert bool(results["prepare"]) == (first == "prepare")
    assert len(current["pending"]) == (1 if first == "prepare" else 0)
    if change == "pause":
        assert current["state"] == "paused"
        assert current["control_generation"] == snapshot["control_generation"] + 1
    else:
        assert current["task"]["revision"] == ref[1] + 1
        assert current["task"]["goal"] == "Revised"
    if first == "prepare":
        with a.session_store._connect() as conn:
            original = conn.execute(
                "SELECT task_id,task_revision FROM runtime_attempts WHERE id=?",
                (results["prepare"],)).fetchone()
        assert original == ref
    assert a.llm.main_calls == 0
