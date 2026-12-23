"""M6.4: same shared path, separate goals, real local file tools."""
import pytest
from conftest import pairing_ok
from test_runtime_m6 import start, write
from test_task_goal import snapshot

pytestmark = pytest.mark.core


def read(path):
    return "read_file", {"path": str(path)}


def test_shared_file_return_preview_restart(start, tmp_path):
    path = tmp_path / "shared.txt"
    path.write_text("first")
    a = start(read(path))
    a.task_command("/task set Inspect config")
    a.chat("read")
    first = snapshot(a)
    a.task_command("/task new Change config")
    a.llm.script.append(write(path, "later"))
    a.chat("change")
    assert path.read_text() == "later"
    a.task_command("/task preview on " + first["id"][:8])
    assert not snapshot(a)["preview"]
    result = a.task_command("/task switch " + first["id"])
    assert "仅预览" in result and "已变化" in result
    sid = a.current_session_id
    a.session_store.release_session_lock(sid, a._session_owner)
    b = start(read(path), write(path, "wrong"))
    assert b.resume_session(sid)
    assert "已变化" in b.recovery_status() and b.llm.main_calls == 0
    assert "仅预览" in b.chat("show differences")
    assert any("later" in str(ms) for ms in b.llm.seen_messages)
    assert path.read_text() == "later" and pairing_ok(b.history)[0]
    assert "已变化" not in b.recovery_status()
    b.task_command("/task preview off")
    b.llm.script.append(write(path, "approved"))
    b.chat("apply")
    assert path.read_text() == "approved"


@pytest.mark.parametrize("tool", ["terminal", "edit_file", "write_file", "custom", "web_search", "plan"])
def test_preview_blocks_even_if_model_ignores_catalog(start, tool):
    a = start((tool, {"action": "write", "content": "blocked"} if tool == "plan" else {"command": "fixture"}))
    a.task_command("/task set A")
    a.task_command("/task preview on")
    a.task_command("/task revise Still A")
    assert snapshot(a)["preview"]
    chat = a.llm.chat
    def capture(**kw):
        if kw.get("tools"):
            assert {t["function"]["name"] for t in kw["tools"]} == {"read_file", "lookup_context", "plan"}
            plan = next(t["function"] for t in kw["tools"] if t["function"]["name"] == "plan")
            assert plan["parameters"]["properties"] == {"action": {"type": "string", "enum": ["read"]}}
        return chat(**kw)
    a.llm.chat = capture
    a.tools.dispatch = lambda *_: pytest.fail("forbidden tool dispatched")
    assert "仅预览" in a.chat("go")
    assert not a.session_store.runtime_snapshot(a.current_session_id)["pending"]
    assert pairing_ok(a.history)[0]


def test_changed_file_requires_new_observation(start, tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("v1")
    a = start(read(path))
    a.task_command("/task set A")
    a.chat("inspect")
    a.history = a.history[:1]
    a._persist_history()
    path.write_text("v2")
    a.llm.script.append(write(path, "lost"))
    assert "重新读取" in a.chat("apply old plan")
    assert path.read_text() == "v2"
    a.llm.script.extend([read(path), write(path, "v3")])
    a.chat("read and update")
    assert path.read_text() == "v3"


def test_change_while_confirming_does_not_overwrite(start, tmp_path, monkeypatch):
    import core
    path = tmp_path / "report.txt"
    path.write_text("AAA")
    a = start(read(path))
    a.task_command("/task set A")
    a.chat("read")
    a.autopilot = False
    a.llm.script.append(write(path, "CCC"))
    def confirm(*_):
        path.write_text("BBB")
        return "y"
    monkeypatch.setattr(core, "read_plain", confirm)
    assert "重新读取" in a.chat("overwrite")
    assert path.read_text() == "BBB" and pairing_ok(a.history)[0]
    assert not a.session_store.runtime_snapshot(a.current_session_id)["pending"]


def test_same_batch_read_cannot_authorize_write(start, tmp_path):
    import json
    from conftest import _Msg, _TC
    path = tmp_path / "shared.txt"
    path.write_text("current")
    a = start()
    a.task_command("/task set A")
    a.llm.chat = lambda **kw: _Msg(tool_calls=[
        _TC(i, name, json.dumps(args)) for i, (name, args) in
        enumerate([read(path), write(path, "wrong")])])
    assert "核对" in a.chat("check current")
    assert path.read_text() == "current" and pairing_ok(a.history)[0]


def test_preview_guard_in_store_and_task_locality(start):
    a = start()
    a.task_command("/task set A")
    a.task_command("/task preview on")
    task = snapshot(a)
    store = a.session_store
    assert store.prepare_attempt(a.current_session_id, a._session_owner, "terminal", "id",
                                 task_ref=store.task_ref(task)) is None
    a.task_command("/task new B")
    assert not snapshot(a)["preview"]
    a.task_command("/task switch " + task["id"])
    assert snapshot(a)["preview"]
    assert "仅预览" in a.task_command("/task")


def test_previous_write_and_missing_file_are_reported(start, tmp_path):
    path = tmp_path / "report.txt"
    a = start(write(path, "original"))
    a.task_command("/task set A")
    a.chat("write")
    assert "内容与上次一致" in a.recovery_status()
    path.rename(tmp_path / "renamed")
    assert "无法核实" in a.recovery_status()
    a.llm.script.append(("terminal", {"command": "echo fixture"}))
    a.tools.dispatch = lambda *_: pytest.fail("unverified terminal")
    assert "重新读取" in a.chat("run")


@pytest.mark.parametrize("case", ["wrong_path", "next_turn", "same_target", "changed_again", "preview"])
def test_independence_is_narrow(start, tmp_path, case):
    source = tmp_path / "input"
    source.write_text("v1")
    out = tmp_path / "output file"
    a = start(read(source))
    a.task_command("/task set A")
    a.chat("read")
    source.write_text("v2")
    if case == "same_target":
        assert "重新读取" in a.task_command(f"/task independent {source}")
        out = source
    else:
        assert "已声明" in a.task_command(f"/task independent {out}")
    if case == "wrong_path":
        out = tmp_path / "other"
    if case == "next_turn":
        a.chat("question")
    if case == "preview":
        a.task_command("/task preview on")
    if case == "changed_again":
        # A second input, newly stale after the exception, is still protected.
        other = tmp_path / "other"
        other.write_text("old")
        a.llm.script.append(read(other))
        a.chat("read other")
        a.task_command(f"/task independent {out}")
        other.write_text("new")
    a.llm.script.append(write(out, "bad"))
    a.tools.dispatch = lambda *_: pytest.fail("exception escaped its scope")
    assert "未执行" in a.chat("write")
    assert source.read_text() == "v2"


def test_back_follows_nested_insertions(start):
    a = start()
    for cmd in ["/task set A", "/task new B", "/task new C"]:
        a.task_command(cmd)
    a.task_command("/task back preview")
    assert snapshot(a)["goal"] == "B" and snapshot(a)["preview"]
    a.task_command("/task back")
    assert snapshot(a)["goal"] == "A" and not snapshot(a)["preview"]
    assert "/task list" in a.task_command("/task back")
    assert snapshot(a)["goal"] == "A"


def test_preview_denied_terminal_still_delivers_notice_once(start, tmp_path):
    path = tmp_path / "schedule.txt"
    path.write_text("Review meeting: Tuesday 15:00")
    a = start(read(path), ("terminal", {"command": "echo fixture"}))
    a.task_command("/task set Prepare notice")
    a.task_command("/task preview on")
    a.llm.bypass_text = "Review meeting: Tuesday 15:00 (date TBD)"
    calls = []
    dispatch = a.tools.dispatch
    def observe(name, args):
        calls.append(name)
        assert name == "read_file"
        return dispatch(name, args)
    a.tools.dispatch = observe
    reply = a.chat("Show the final notice")
    assert "Tuesday 15:00" in reply and "仅预览" in reply
    assert calls == ["read_file"] and a.llm.bypass_calls == 1
    final = a.llm.seen_messages[-1]
    assert any(m["role"] == "tool" and "Tuesday 15:00" in m["content"] for m in final)
    assert pairing_ok(final)[0] and pairing_ok(a.history)[0]
    assert a.history[-1]["content"] == reply


@pytest.mark.parametrize("event", ["stop", "retry", "failure"])
def test_preview_finish_is_bounded_and_interruptible(start, event):
    import core
    from conftest import _Msg, _TC
    a = start(("terminal", {"command": "echo fixture"}))
    a.task_command("/task set A")
    a.task_command("/task preview on")
    a.tools.dispatch = lambda *_: pytest.fail("preview dispatched")
    chat = a.llm.chat
    attempts = []
    def finish(**kw):
        if kw.get("tools"):
            return chat(**kw)
        attempts.append(1)
        if event == "stop":
            a._input_source.busy.submit("/p")
            return _Msg("late response")
        if event == "failure":
            raise RuntimeError("offline")
        return _Msg(tool_calls=[_TC(2, "terminal", "{}")])
    a.llm.chat = finish
    answer = a.chat("preview")
    assert attempts == [1] and pairing_ok(a.history)[0]
    assert "late response" not in str(a.history)
    if event == "stop":
        assert answer == core.INTERRUPTED_TEXT
    else:
        assert "未能生成完整答复" in answer


def test_plan_preview_and_task_version(start, monkeypatch):
    from tools.plan import plan_target
    from tools.registry import file_version
    import os
    a = start(("plan", {"action": "write", "content": "first"}))
    a.task_command("/task set A")
    store, sid = a.session_store, a.current_session_id
    rows = []
    dispatch = a.tools.dispatch

    def capture(name, args):
        with store._connect() as conn:
            rows.extend(conn.execute("SELECT tool, resource_key FROM runtime_attempts "
                                     "WHERE session_id=? AND status='pending'", (sid,)))
        return dispatch(name, args)

    monkeypatch.setattr(a.tools, "dispatch", capture)
    a.chat("plan")
    target = plan_target()
    a.task_command("/task preview on")
    task = snapshot(a)
    for action in ("write", None, "invalid"):
        assert store.prepare_attempt(sid, a._session_owner, "plan", "id",
                                     task_ref=store.task_ref(task), plan_action=action) is None
    a.llm.script.append(("plan", {"action": "read"}))
    a.chat("inspect")
    assert any(m["role"] == "tool" and "1|first" in str(m["content"]) for m in a.history)
    a.task_command("/task preview off")
    a.llm.script.append(("plan", {"action": "write", "content": "updated"}))
    a.chat("update")
    with open(target, encoding="utf8") as f:
        assert f.read() == "updated"
    assert store.task_files(sid, task["id"]) == [(os.path.normcase(target), file_version(target), "未验证")]
    assert not store.runtime_snapshot(sid)["pending"]
    key = a._write_resource("plan", {"action": "write"})
    assert key and rows == [("plan.write", key), ("plan.read", None), ("plan.write", key)]


def test_plan_read_blocks_same_batch_write(start):
    import json
    from conftest import _Msg, _TC
    from tools.plan import plan_target
    from pathlib import Path
    a = start()
    a.task_command("/task set A")
    target = Path(plan_target())
    target.write_text("before")
    a.llm.chat = lambda **kw: _Msg(tool_calls=[
        _TC(1, "plan", json.dumps({"action": "read"})),
        _TC(2, "plan", json.dumps({"action": "write", "content": "wrong"}))])
    assert "核对" in a.chat("check")
    assert target.read_text() == "before" and pairing_ok(a.history)[0]
