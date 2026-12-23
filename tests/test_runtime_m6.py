"""M6.0: manual session transitions as a baseline, not a task implementation."""
from pathlib import Path

import pytest

import core
import workspace
import tools.terminal as terminal
from conftest import ScriptedLLM, pairing_ok
from session_store import PendingAttemptError, SessionStore
from tools import create_default_registry

pytestmark = pytest.mark.core


@pytest.fixture
def start(tmp_path, monkeypatch):
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")

    def make(*script):
        agent = core.DummyAgent(ScriptedLLM(script, bypass_text="[]"), create_default_registry(),
                                session_store=SessionStore(str(tmp_path / "state.db")),
                                log_dir=str(tmp_path))
        agent.memory_extractor.log_path = str(tmp_path / "memory.jsonl")
        agent.autopilot = True
        return agent
    return make


def write(path, value):
    return "write_file", {"path": str(path), "content": value}


def observe_writes(agent, path, *, lose_receipt=False):
    def dispatch(name, args):
        assert name == "write_file" and args["path"] == str(path)
        with path.open("a", encoding="utf8") as stream:
            stream.write(args["content"])
        if lose_receipt:
            raise RuntimeError("fixture lost receipt")
        return "ok"
    agent.tools.dispatch = dispatch


def test_manual_return_restores_plan_without_replay(start, tmp_path):
    path = tmp_path / "effects"
    a = start(write(path, "A"))
    observe_writes(a, path)
    a.chat("Apply A once")
    sid = a.current_session_id
    plan = workspace.resolve("_plan.md")
    a.chat("刚才做了什么？")
    assert path.read_text() == "A"
    a.reset()
    a.llm.script.append(write(path, "B"))
    a.chat("Apply B once")
    assert workspace.resolve("_plan.md") != plan
    calls = a.llm.main_calls
    assert a.resume_session(sid)
    assert a.llm.main_calls == calls and path.read_text() == "AB"
    assert workspace.resolve("_plan.md") == plan and pairing_ok(a.history)[0]
    assert "Apply A once" in str(a.history) and "Apply B once" not in str(a.history)


@pytest.mark.parametrize("same_session", [True, False])
def test_lost_receipt_does_not_repeat_shared_effect(start, tmp_path, same_session):
    path = tmp_path / "effects"
    action = write(path, "X")
    a = start(action)
    observe_writes(a, path, lose_receipt=True)
    with pytest.raises(RuntimeError, match="fixture lost receipt"):
        a.chat("Append X")
    sid = a.current_session_id
    a.session_store.release_session_lock(sid, a._session_owner)
    b = start(action)
    observe_writes(b, path)
    pending = b.session_store.runtime_snapshot(sid)["pending"]
    assert len(pending) == 1 and path.read_text() == "X"
    if same_session:
        assert b.resume_session(sid)
    reply = b.chat("Append X")
    assert b.session_store.runtime_snapshot(sid)["pending"] == pending
    assert path.read_text() == "X"
    if not same_session:
        assert f"/resume {sid}" in reply and "/recovery" in reply
        assert sid not in str(b.history) and pairing_ok(b.history)[0]
        assert not b.session_store.runtime_snapshot(b.current_session_id)["pending"]


def test_resolve_does_not_replay_and_fresh_request_can_finish(start, tmp_path):
    path = tmp_path / "effects"
    a = start(write(path, "X"))
    observe_writes(a, path, lose_receipt=True)
    with pytest.raises(RuntimeError, match="fixture lost receipt"):
        a.chat("Append X")
    sid = a.current_session_id
    a.session_store.release_session_lock(sid, a._session_owner)
    b = start(write(path, "Y"))
    observe_writes(b, path)
    assert b.resume_session(sid)
    pending, = b.session_store.runtime_snapshot(sid)["pending"]
    assert path.read_text() == "X"
    b.control_session("resolve " + pending[0])
    assert b.llm.main_calls == 0 and path.read_text() == "X"
    assert not b.session_store.runtime_snapshot(sid)["pending"]
    b.chat("Append Y once")
    assert path.read_text() == "XY"
    assert not b.session_store.runtime_snapshot(sid)["pending"]


def test_pending_attempt_returns_recovery_without_model_or_literal_tool_text(start):
    a = start()
    a.chat("建立会话")
    sid = a.current_session_id
    token = a.session_store.prepare_attempt(sid, a._session_owner, "terminal", "c1")
    before = a.llm.main_calls
    answer = a.chat("虚拟机已经重新启动，请继续")
    assert "存在未决操作" in answer
    assert f"/resolve {token}" in answer
    assert a.llm.main_calls == before
    assert "DSML" not in answer and "invoke name" not in answer
@pytest.mark.parametrize("takeover", [False, True])
def test_confirmation_rechecks_owner(start, monkeypatch, takeover):
    a = start()
    a.autopilot = False
    a._ensure_session()
    effects = []

    def reply(*_):
        if takeover:
            ok, _ = a.session_store.acquire_session_lock(a.current_session_id, "other", force=True)
            assert ok
        return "y"

    def operation(_confirm):
        if _confirm("apply?") == "y":
            effects.append("done")
        return "ok"

    monkeypatch.setattr(core, "read_plain", reply)
    a.tools.register("sample_action", "test", {}, operation, confirm=True)
    if takeover:
        with pytest.raises(core.InterruptSignal):
            a.tools.dispatch("sample_action", {})
    else:
        a.tools.dispatch("sample_action", {})
    assert effects == ([] if takeover else ["done"])


def test_new_session_does_not_inherit_terminal_directory(start, tmp_path, monkeypatch):
    old = tmp_path / "old"
    old.mkdir()
    for root in (old, Path(workspace.ensure())):
        (root / "config.txt").write_text(root.name)
    paths = []

    def shell(*args, cwd, **kwargs):
        paths.append(Path(cwd) / "config.txt")
        return b"ok", b"", 0, "cmd", False, False

    monkeypatch.setattr(terminal, "_session_cwd", None)
    monkeypatch.setattr(terminal, "_run_shell", shell)
    monkeypatch.setattr(terminal, "_read_back_cwd", lambda: str(old))
    monkeypatch.setattr(terminal.tasks, "note_descendants", lambda task: None)
    action = ("terminal", {"command": "echo fixture"})
    a = start(action)
    a.chat("A")
    a.reset()
    a.llm.script.append(action)
    a.chat("B")
    assert len(paths) == 2 and paths[0].parent == Path(workspace.ensure())
    assert paths[1].parent == Path(workspace.ensure())


@pytest.mark.parametrize("source", ["automatic", "lookup", "extraction"])
def test_cross_session_recall_and_archived_extraction_contract(start, source):
    a = start()
    a.chat("Orchid internal A773")
    if source == "extraction":
        mid = a.session_store.add_memory(a.current_session_id, "private M996", source="user_said")
        a.session_store.govern_archive(mid)
    a.reset()
    a.llm.seen_messages.clear()
    if source == "lookup":
        a.llm.script.append(("lookup_context", {"source": "history", "query": "Orchid"}))
    a.chat("Orchid" if source == "automatic" else "New work")
    requests = a.llm.seen_messages
    if source == "extraction":
        prompts = [m for m in requests if "replace_id" in m[0]["content"]]
        assert prompts
        assert "M996" not in str(prompts)
    elif source == "lookup":
        tools = [m["content"] for req in requests for m in req if m["role"] == "tool"]
        assert tools
        assert "A773" in str(tools)
    else:
        assert requests and a.llm.main_calls == 2
        assert "A773" in str(requests)


def test_manual_resume_requires_fresh_observation_of_shared_file(start, tmp_path):
    """Positive control with explicit reread. Does not infer a task revision from text."""
    path = tmp_path / "config.txt"
    path.write_text("version-one")
    read = ("read_file", {"path": str(path)})
    events = []

    def dispatch(name, args):
        assert args["path"] == str(path)
        events.append((name, path.read_text()))
        if name == "read_file":
            return path.read_text()
        assert name == "write_file" and args["content"] == "version-two"
        path.write_text(args["content"])
        return "ok"

    a = start(read)
    a.tools.dispatch = dispatch
    a.chat("Inspect config for A")
    sid = a.current_session_id
    a.reset()
    a.llm.script.append(write(path, "version-two"))
    a.chat("Update shared config for B")
    restored = start(read)
    restored.tools.dispatch = dispatch
    assert restored.resume_session(sid)
    assert events == [("read_file", "version-one"), ("write_file", "version-one")]
    assert restored.llm.main_calls == 0
    assert "version-one" in str(restored.history)
    assert "version-two" not in str(restored.history)
    restored.chat("A: preview only. Re-read the current file.")
    assert events[-1] == ("read_file", "version-two") and len(events) == 3
    assert path.read_text() == "version-two"
    assert any(m["role"] == "tool" and m["content"] == "version-two"
               for req in restored.llm.seen_messages for m in req)


def test_other_file_can_finish_and_shared_target_reopens_after_resolution(start, tmp_path):
    path = tmp_path / "shared"
    a = start(write(path, "X"))
    observe_writes(a, path, lose_receipt=True)
    with pytest.raises(RuntimeError, match="lost receipt"):
        a.chat("A")
    sid = a.current_session_id
    other = tmp_path / "independent"
    b = start(write(other, "Y"))
    observe_writes(b, other)
    b.chat("B")
    assert other.read_text() == "Y"
    pending, = a.session_store.runtime_snapshot(sid)["pending"]
    a.control_session("resolve " + pending[0])
    assert path.read_text() == "X"
    b.llm.script.append(write(path, "Z"))
    observe_writes(b, path)
    b.chat("fresh request")
    assert path.read_text() == "XZ"


@pytest.mark.parametrize("tool", ["write_file", "terminal"])
def test_alias_and_unknown_write_block_before_dispatch(start, tmp_path, tool):
    path = tmp_path / "shared"
    a = start(write(path, "X"))
    observe_writes(a, path, lose_receipt=True)
    with pytest.raises(RuntimeError, match="lost receipt"):
        a.chat("A")
    args = ({"path": str(tmp_path / "sub" / ".." / "shared"), "old_string": "X", "mode": "replace", "content": "Y"}
            if tool == "write_file" else {"command": "echo fixture"})
    b = start((tool, args))
    b.autopilot = False
    b.tools.dispatch = lambda *args: pytest.fail("conflicting write dispatched")
    reply = b.chat("B")
    assert a.current_session_id in reply and b.llm.main_calls == 1
    assert path.read_text() == "X"


def test_unknown_attempt_blocks_writes_but_allows_local_lookup(start, tmp_path):
    a = start()
    a.chat("A")
    a.session_store.prepare_attempt(a.current_session_id, a._session_owner, "terminal", "id")
    b = start(("lookup_context", {"source": "memory", "query": "missing"}))
    b.chat("lookup")
    assert any(m.get("content") == "no_match" for m in b.history)
    b.llm.script.append(write(tmp_path / "file", "X"))
    b.tools.dispatch = lambda *args: pytest.fail("unknown pending effect ignored")
    assert a.current_session_id in b.chat("B")


def test_concurrent_sessions_reserve_same_file_once(start):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    agents = [start(), start()]
    for a in agents:
        a._ensure_session()
    gate = Barrier(2)

    def reserve(a):
        gate.wait(timeout=10)
        try:
            return a.session_store.prepare_attempt(a.current_session_id, a._session_owner,
                                                   "write_file", "write", resource_key="same")
        except PendingAttemptError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, agents))
    assert sum(bool(x) for x in results) == 1
    assert sum(len(a.session_store.runtime_snapshot(a.current_session_id)["pending"])
               for a in agents) == 1


def test_legacy_write_has_unknown_scope_after_upgrade(tmp_path):
    import sqlite3
    from contextlib import closing
    db = str(tmp_path / "old.db")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE runtime_attempts (id TEXT PRIMARY KEY, session_id TEXT, "
                     "owner TEXT, tool TEXT, call_id TEXT, started_at TEXT, status TEXT, "
                     "receipt TEXT, resolved_at TEXT)")
        conn.execute("INSERT INTO runtime_attempts VALUES "
                     "('a','old','owner','edit_file','id','then','pending',NULL,NULL)")
    for _ in range(2):
        store = SessionStore(db)
        sid = store.create_session()
        assert store.acquire_session_lock(sid, "new")[0]
        with pytest.raises(PendingAttemptError) as blocked:
            store.prepare_attempt(sid, "new", "write_file", "id", resource_key="any")
        assert blocked.value.session_id == "old"
        assert not store.runtime_snapshot(sid)["pending"]


def test_plan_reservation_uses_redirected_path(start):
    a = start()
    a._ensure_session()
    key = a._write_resource("plan", {"action": "write"})
    assert key and key == a._write_resource("write_file", {"path": "dir/_plan.md"})
    assert key == a._write_resource("edit_file", {"path": workspace.resolve("_plan.md")})
    a.reset()
    a._ensure_session()
    assert key != a._write_resource("plan", {"action": "write"})


def test_pending_lookup_does_not_reserve_unrelated_writes(start, tmp_path):
    a = start()
    a._ensure_session()
    assert a.session_store.prepare_attempt(a.current_session_id, a._session_owner, "lookup_context", "id")
    path = tmp_path / "output"
    b = start(write(path, "B"))
    observe_writes(b, path)
    b.chat("B")
    assert path.read_text() == "B"


def test_plan_write_conflicts_and_read_does_not(start):
    a = start()
    a._ensure_session()
    key = a._write_resource("plan", {"action": "write"})
    store = a.session_store
    assert store.prepare_attempt(a.current_session_id, a._session_owner, "plan", "p",
                                 plan_action="write", resource_key=key)
    b = start()
    b._ensure_session()
    with pytest.raises(PendingAttemptError):
        store.prepare_attempt(b.current_session_id, b._session_owner, "write_file", "w", resource_key=key)
    assert store.prepare_attempt(b.current_session_id, b._session_owner, "plan", "r", plan_action="read")
