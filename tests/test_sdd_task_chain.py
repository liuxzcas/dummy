"""B02: task supplement through real file effect and unknown recovery."""
import pytest
from conftest import _Msg, pairing_ok
from test_runtime_recovery import agent, release


@pytest.mark.parametrize("lose_receipt", [False, True])
def test_revision_file_recovery_chain(tmp_path, monkeypatch, lose_receipt):
    target = tmp_path / "task.txt"
    target.write_text("initial", encoding="utf-8")
    a = agent(tmp_path, monkeypatch, [
        ("read_file", {"path": str(target)}),
        ("write_file", {"path": str(target), "content": "revised-effect"})])
    a.task_command("/task set Update the specified file")
    original_task = a.session_store.runtime_snapshot(a.current_session_id)["task"]
    supplement = "Use revised-effect as the content, after reading the current file"
    chat = a.llm.chat
    requests = []
    def revise(**kwargs):
        if kwargs.get("tools"):
            requests.append(kwargs["messages"])
            if len(requests) == 1:
                a._input_source.busy.submit(supplement)
                return _Msg(content="stale-answer-must-not-be-adopted")
        return chat(**kwargs)
    monkeypatch.setattr(a.llm, "chat", revise)
    dispatch = a.tools.dispatch
    effects = []
    def observed(name, args):
        result = dispatch(name, args)
        effects.append(name)
        if name == "write_file" and lose_receipt:
            raise RuntimeError("effect happened but receipt lost")
        return result
    monkeypatch.setattr(a.tools, "dispatch", observed)
    if lose_receipt:
        with pytest.raises(RuntimeError, match="receipt lost"):
            a.chat("Apply the requested update")
    else:
        a.chat("Apply the requested update")
    sid, store = a.current_session_id, a.session_store
    task = store.runtime_snapshot(sid)["task"]
    assert task["id"] == original_task["id"]
    assert task["revision"] == original_task["revision"] + 1
    assert task["notes"] == [supplement]
    assert supplement not in str(requests[0]) and supplement in str(requests[1])
    assert effects == ["read_file", "write_file"]
    assert target.read_text(encoding="utf-8") == "revised-effect"
    history = store.load_history(sid)
    assert "stale-answer-must-not-be-adopted" not in str(history)
    assert sum(m.get("content") == supplement for m in history) == 1
    pending = store.runtime_snapshot(sid)["pending"]
    assert bool(pending) == lose_receipt
    if lose_receipt:
        with store._connect() as conn:
            row = conn.execute("SELECT task_id,task_revision FROM runtime_attempts WHERE id=?", (pending[0][0],)).fetchone()
        assert row == (task["id"], task["revision"])
    release(a)
    b = agent(tmp_path, monkeypatch, [
        ("read_file", {"path": str(target)}),
        ("write_file", {"path": str(target), "content": "fresh-effect"})])
    assert b.resume_session(sid)
    assert b.llm.main_calls == 0
    assert b.session_store.runtime_snapshot(sid)["task"]["notes"] == [supplement]
    if lose_receipt:
        b.chat("continue")
        assert b.llm.main_calls == 0
        b.control_session("resolve " + pending[0][0])
        assert b.llm.main_calls == 0
        assert target.read_text(encoding="utf-8") == "revised-effect"
    b.chat("Read the actual current file, then replace it with fresh-effect")
    assert target.read_text(encoding="utf-8") == "fresh-effect"
    assert not b.session_store.runtime_snapshot(sid)["pending"]
    assert any("revised-effect" in str(ms) for ms in b.llm.seen_messages)
    assert pairing_ok(b.session_store.load_history(sid))[0]
