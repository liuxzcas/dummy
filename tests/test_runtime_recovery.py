"""M4: recovery is not permission to replay an action."""
import pytest
import core
from conftest import ScriptedLLM
from session_store import SessionStore, INTERRUPTED_TEXT
from tools import create_default_registry


def agent(tmp_path, monkeypatch, script=(), prompt=None):
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    a = core.DummyAgent(ScriptedLLM(script), create_default_registry(),
                        session_store=SessionStore(str(tmp_path / "state.db")),
                        system_prompt=prompt)
    a.autopilot = True
    a.memory_extractor.log_path = str(tmp_path / "memory.jsonl")
    return a


def release(a):
    a.session_store.release_session_lock(a.current_session_id, a._session_owner)


def test_resume_uses_current_rules_and_preserves_history(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch)
    sid = a.session_store.create_session()
    a.session_store.save_history(sid, [
        {"role": "system", "content": "old-policy"},
        {"role": "user", "content": "previous instruction"},
        {"role": "assistant", "content": "previous answer"}])
    assert a.resume_session(sid)
    a.chat("hello")
    sent = next(ms for ms in a.llm.seen_messages if ms[0]["role"] == "system"
                and any(m["content"] == "previous instruction" for m in ms))
    assert "old-policy" not in sent[0]["content"]
    assert "仓库对比要核实" in sent[0]["content"]
    assert "恢复" in sent[0]["content"]
    assert sent[1]["content"] == "previous instruction"
    assert "恢复会话后的新输入" in sent[-1]["content"]
    assert a.session_store.load_history(sid)[-2]["content"] == "hello"


def test_new_run_rejects_previous_writer(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch)
    a.chat("old")
    sid = a.current_session_id
    release(a)
    b = agent(tmp_path, monkeypatch)
    assert b.resume_session(sid)
    b.chat("new")
    with pytest.raises(RuntimeError):
        a._persist_history()
    assert any(m.get("content") == "new" for m in b.session_store.load_history(sid))


def test_crash_before_reply_never_replays(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch, [("terminal", {"command": "echo old"})])
    def fail(*args):
        raise RuntimeError("lost receipt")
    a.tools.dispatch = fail
    with pytest.raises(RuntimeError, match="lost receipt"):
        a.chat("start")
    release(a)
    b = agent(tmp_path, monkeypatch, [("terminal", {"command": "echo old"})])
    assert b.resume_session(a.current_session_id)
    calls = []
    b.tools.dispatch = lambda *args: calls.append(args) or "ok"
    b.chat("continue")
    assert not calls
    assert "terminal" in b.recovery_status()


@pytest.mark.parametrize("command,state", [("pause", "paused"), ("cancel", "cancelled")])
def test_busy_control_survives_resume(tmp_path, monkeypatch, command, state):
    a = agent(tmp_path, monkeypatch, [("terminal", {"command": "echo test"})])
    old_chat = a.llm.chat
    def stop(**kw):
        if kw.get("tools"):
            assert "已保存" in a._input_source.busy.submit("/" + command)
        return old_chat(**kw)
    a.llm.chat = stop
    a.tools.dispatch = lambda *args: pytest.fail("dispatched after stop")
    assert a.chat("go") == INTERRUPTED_TEXT
    sid = a.current_session_id
    release(a)
    b = agent(tmp_path, monkeypatch)
    assert b.resume_session(sid)
    b.chat("continue")
    assert b.llm.main_calls == 0
    assert b.session_store.runtime_snapshot(sid)["state"] == state
    b.control_session("continue")
    b.chat("next")
    assert b.llm.main_calls == int(command == "pause")


def test_custom_prompt_and_run_boundary(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch, prompt="user-defined rules")
    a.chat("hello")
    sid = a.current_session_id
    old = a._session_owner
    assert a.resume_session(sid)
    assert a._session_owner != old
    release(a)
    b = agent(tmp_path, monkeypatch)
    assert b.resume_session(sid)
    assert b.history[0]["content"].startswith("user-defined rules")
    b.reset()
    assert "user-defined rules" not in b.history[0]["content"]


def test_late_receipt_only_updates_original_attempt(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch)
    a.chat("first")
    sid, store = a.current_session_id, a.session_store
    token = store.prepare_attempt(sid, a._session_owner, "terminal", "c1")
    release(a)
    b = agent(tmp_path, monkeypatch)
    assert b.resume_session(sid)
    b.control_session("pause")
    for value in ("receipt-1", "receipt-2"):
        store.record_late_receipt(sid, a._session_owner, token, value)
    assert "receipt-1" in b.recovery_status() and "receipt-2" not in b.recovery_status()
    b.control_session("resolve " + token)
    assert not store.runtime_snapshot(sid)["pending"]
    assert store.runtime_snapshot(sid)["state"] == "paused"
    assert b.llm.main_calls == 0


def test_save_failure_is_not_acknowledged(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch)
    a._ensure_session()
    busy = a._input_source.busy
    busy.begin(a.current_session_id)
    with monkeypatch.context() as m:
        def fail(*args):
            raise OSError("disk full")
        m.setattr(a.session_store, "set_control", fail)
        assert "保存失败" in busy.submit("/pause")
        assert busy.stopped()
    busy.finish()
    assert a.chat("continue") == INTERRUPTED_TEXT
    assert "保存失败" in a.recovery_status()
    assert not a.llm.main_calls
    a.control_session("pause")
    assert "已暂停" in a.recovery_status()


def test_normal_history_and_settlement_are_atomic(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch)
    a.chat("test")
    sid, store = a.current_session_id, a.session_store
    token = store.prepare_attempt(sid, a._session_owner, "terminal", "id")
    with monkeypatch.context() as m:
        def fail(*args):
            raise RuntimeError("no index")
        m.setattr(store, "_sync_fts_for_session", fail)
        with pytest.raises(RuntimeError, match="no index"):
            store.save_history(sid, [], owner=a._session_owner, settled=[token])
    assert store.runtime_snapshot(sid)["pending"][0][0] == token
    assert store.load_history(sid)


@pytest.mark.parametrize("command", ["pause", "cancel", "none"])
def test_process_exit_between_dispatch_and_return(tmp_path, monkeypatch, command):
    import os
    import subprocess
    import sys
    from pathlib import Path
    import stale_locks
    script = """
import os,sys
sys.path.insert(0, 'tests')
from conftest import ScriptedLLM
from core import DummyAgent
from session_store import SessionStore
from tools import create_default_registry
from pathlib import Path
base = Path(sys.argv[1])
a = DummyAgent(ScriptedLLM([('terminal', {'command': 'echo crash'})]),
               create_default_registry(), session_store=SessionStore(str(base/'state.db')),
               log_dir=str(base))
a.autopilot = True
def dispatch(*args):
    (base/'sid').write_text(a.current_session_id)
    if sys.argv[2] != 'none':
        a.control_session(sys.argv[2])
    os._exit(23)
a.tools.dispatch = dispatch
a.chat('start')
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path), command],
                            cwd=Path(__file__).resolve().parents[1], timeout=20,
                            env=dict(os.environ, DUMMY_NO_INTERRUPT_LISTENER="1",
                                     PYTHONIOENCODING="utf8"), capture_output=True)
    assert result.returncode == 23, result.stderr
    sid = (tmp_path / "sid").read_text()
    b = agent(tmp_path, monkeypatch, [("terminal", {"command": "echo crash"})])
    store = b.session_store
    stale_locks.clean_stale_locks(store)
    assert b.resume_session(sid)
    snap = store.runtime_snapshot(sid)
    assert snap["state"] == {"pause": "paused", "cancel": "cancelled", "none": "ready"}[command]
    assert len(snap["pending"]) == 1
    b.tools.dispatch = lambda *args: pytest.fail("automatic replay")
    b.chat("continue")
    assert store.runtime_snapshot(sid)["pending"] == snap["pending"]


def test_archive_rechecks_pending_and_delete_cleans(tmp_path, monkeypatch):
    import retention
    a = agent(tmp_path, monkeypatch)
    a.chat("hello")
    sid, store = a.current_session_id, a.session_store
    store.prepare_attempt(sid, a._session_owner, "terminal", "c1")
    release(a)
    with pytest.raises(RuntimeError, match="未决"):
        retention.archive_sessions(store, [sid], str(tmp_path / "archive"))
    from main import delete_session_command
    assert "未决" in delete_session_command(a, sid)[0]
    assert a.current_session_id == sid
    pending, = store.runtime_snapshot(sid)["pending"]
    assert a.resume_session(sid)
    a.control_session("resolve " + pending[0])
    release(a)
    assert store.delete_session(sid)
    with store._connect() as conn:
        assert not conn.execute("SELECT 1 FROM runtime_attempts WHERE session_id=?", (sid,)).fetchone()


def test_old_session_schema_upgrades_idempotently(tmp_path):
    import sqlite3
    from contextlib import closing
    path = str(tmp_path / "old.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, created_at TEXT, updated_at TEXT)")
        conn.execute("INSERT INTO sessions VALUES ('old','then','then')")
    store = SessionStore(path)
    assert store.runtime_snapshot("old")["state"] == "ready"
    assert store.acquire_session_lock("old", "owner")[0]
    store.set_control("old", "owner", "pause")
    assert SessionStore(path).runtime_snapshot("old")["state"] == "paused"


def test_timeout_late_worker_cannot_resume_or_overwrite(tmp_path, monkeypatch):
    from threading import Event
    import time
    a = agent(tmp_path, monkeypatch, [("late", {})])
    release_worker = Event()
    started = Event()

    def late():
        started.set()
        release_worker.wait(5)
        return "external receipt"

    a.tools.register(name="late", parameters={}, description="test", handler=late, timeout=.2)
    try:
        a.chat("go")
        assert started.is_set()
        sid = a.current_session_id
        assert a.session_store.runtime_snapshot(sid)["pending"]
        release(a)
        b = agent(tmp_path, monkeypatch)
        assert b.resume_session(sid)
        b.control_session("pause")
        saved = b.session_store.load_history(sid)
    finally:
        release_worker.set()
    until = time.monotonic() + 3
    while time.monotonic() < until and "external receipt" not in b.recovery_status():
        time.sleep(.02)
    assert "external receipt" in b.recovery_status()
    assert b.session_store.runtime_snapshot(sid)["state"] == "paused"
    assert b.session_store.load_history(sid) == saved


def test_success_text_is_not_a_timeout_signal(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch, [("terminal", {"command": "echo test"})])
    a.tools.dispatch = lambda *args: "文档里有 [超时] 示例"
    a.chat("go")
    assert not a.session_store.runtime_snapshot(a.current_session_id)["pending"]


def test_confirmation_pause_is_not_authorization(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch, [("terminal", {"command": "echo old"})])
    a.autopilot = False
    monkeypatch.setattr(core, "read_plain", lambda *a, **kw: "/pause")
    monkeypatch.setattr("tools.terminal._run_shell", lambda *a, **kw: pytest.fail("started"))
    assert a.chat("start") == INTERRUPTED_TEXT
    snap = a.session_store.runtime_snapshot(a.current_session_id)
    assert snap["state"] == "paused" and not snap["pending"]


def test_old_result_isolated_after_takeover(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch, [("terminal", {"command": "echo old"})])
    b = agent(tmp_path, monkeypatch)
    b.autopilot = False
    monkeypatch.setattr(core, "read_plain", lambda *args, **kw: "y")
    def transfer(*args):
        assert b.resume_session(a.current_session_id)
        b.control_session("cancel")
        return "old receipt"
    a.tools.dispatch = transfer
    with pytest.raises(RuntimeError, match="接管"):
        a.chat("old task")
    assert "old receipt" in b.recovery_status()
    assert b.session_store.runtime_snapshot(b.current_session_id)["state"] == "cancelled"


def test_unknown_attempt_cannot_be_acknowledged_from_other_session(tmp_path, monkeypatch):
    a = agent(tmp_path, monkeypatch)
    a.chat("hello")
    sid, store = a.current_session_id, a.session_store
    token = store.prepare_attempt(sid, a._session_owner, "terminal", "c1")
    a.reset()
    assert "未找到" in a.control_session("resolve " + token)
    assert store.runtime_snapshot(sid)["pending"]


def test_paused_inbox_send_is_not_lost(tmp_path, monkeypatch):
    from main import handle_inbox_command
    a = agent(tmp_path, monkeypatch)
    a.chat("begin")
    busy = a._input_source.busy
    busy.begin(a.current_session_id)
    busy.submit("later")
    busy.submit("/pause")
    busy.finish()
    assert handle_inbox_command(a, "/inbox send") is None
    assert a.pending_input() == ["later"]
    a.control_session("continue")
    assert handle_inbox_command(a, "/inbox send") == "later"
