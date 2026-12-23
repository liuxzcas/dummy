"""Serial task switching through the real chat loop, with synthetic inputs."""
from pathlib import Path

import pytest
import workspace
from conftest import pairing_ok
from test_runtime_m6 import start
from test_task_goal import snapshot

pytestmark = pytest.mark.core


def test_switch_restores_history_and_working_files(start):
    a = start()
    a.task_command("/task set Inspect Atlas")
    a.chat("Orchid A773")
    sid = a.current_session_id
    first = snapshot(a)
    plan = workspace.resolve("_plan.md")
    path = Path(workspace.resolve("config.txt"))
    path.write_text("Version A")
    before = a.llm.main_calls
    a.task_command("/task new Inspect Boreal")
    second = snapshot(a)
    assert first["id"] != second["id"] and sid == a.current_session_id
    assert a.llm.main_calls == before and len(a.history) == 1
    assert workspace.resolve("_plan.md") != plan
    other = Path(workspace.resolve("config.txt"))
    assert other != path and not other.exists()
    other.write_text("Version B")
    a.llm.seen_messages.clear()
    a.llm.script.append(("lookup_context", {"source": "history", "query": "Orchid"}))
    a.chat("Orchid B884")
    assert "A773" not in str(a.llm.seen_messages)
    assert "Atlas" not in str(a.llm.seen_messages)
    assert "scope_restricted" in str(a.llm.seen_messages)
    a.task_command("/task amend " + first["id"][:8] + " Preview Atlas only")
    assert snapshot(a) == second
    assert "Preview Atlas only" in a.task_command("/task list")
    a.session_store.release_session_lock(sid, a._session_owner)
    b = start()
    assert b.resume_session(sid)
    assert snapshot(b) == second
    b.task_command("/task switch " + first["id"][:8])
    assert not b.llm.main_calls and snapshot(b)["revision"] == 2
    assert snapshot(b)["goal"] == "Preview Atlas only"
    assert workspace.resolve("_plan.md") == plan and Path(workspace.resolve("config.txt")) == path
    assert path.read_text() == "Version A" and other.read_text() == "Version B"
    b.chat("Orchid continue")
    assert "A773" in str(b.llm.seen_messages) and "B884" not in str(b.llm.seen_messages)
    assert pairing_ok(b.history)[0]
    b.task_command("/task switch " + second["id"])
    assert "B884" in str(b.history) and "A773" not in str(b.history)


def test_unchanged_goal_cannot_reuse_approval_or_inbox(start):
    a = start()
    a.task_command("/task set A")
    first = snapshot(a)
    guard = a.tools._dispatch_probe
    # Compare at equal task ID and revision during a valid turn, not while idle.
    a._task_ref = a.session_store.task_ref(first)
    assert not guard()
    a._task_ref = (None, None)
    busy = a._input_source.busy
    busy.begin(a._inbox_key())
    busy.submit("y")
    busy.finish()
    assert a.pending_input() == ["y"]
    a.task_command("/task new B")
    assert not a.pending_input()
    a.task_command("/task switch " + first["id"])
    assert snapshot(a) == first and a.pending_input() == ["y"]
    a._task_ref = a.session_store.task_ref(first)
    assert guard() and not a.tools._dispatch_probe() and not a.llm.main_calls


def test_switch_rolls_back_and_blocks_pending(start, monkeypatch):
    a = start()
    a.task_command("/task set A")
    a.chat("A original")
    first = snapshot(a)
    sid, store = a.current_session_id, a.session_store
    old = store.load_history(sid)
    def fail(*_):
        raise RuntimeError("index failure")
    with monkeypatch.context() as m:
        m.setattr(store, "_sync_fts_for_session", fail)
        with pytest.raises(RuntimeError, match="index failure"):
            a.task_command("/task new B")
    assert snapshot(a) == first and store.load_history(sid) == old
    assert store.suspended_tasks(sid) == []
    assert store.prepare_attempt(sid, a._session_owner, "terminal", "id", task_ref=store.task_ref(first))
    assert "未决" in a.task_command("/task new B")
    assert snapshot(a) == first and store.suspended_tasks(sid) == []


def test_no_cross_task_auxiliary_or_global_memory(start, monkeypatch):
    a = start()
    a.task_command("/task set A")
    a.session_store.add_memory(a.current_session_id, "Orchid M996", source="user_said")
    for name in ("_learn_from_correction", "_learn_from_tool_error", "_inject_lessons",
                 "_inject_memories", "_extract_memories"):
        monkeypatch.setattr(a, name, lambda *args: pytest.fail("unscoped auxiliary"))
    a.chat("Orchid A773")
    a.task_command("/task new B")
    a.llm.seen_messages.clear()
    a.llm.script.append(("lookup_context", {"source": "memory", "query": "Orchid"}))
    a.chat("Orchid")
    assert "scope_restricted" in str(a.llm.seen_messages)
    assert "M996" not in str(a.llm.seen_messages)
    assert "A773" not in str(a.llm.seen_messages)


def test_switch_while_chat_in_progress_is_refused(start):
    a = start()
    a.task_command("/task set A")
    chat = a.llm.chat
    def attempt(**kw):
        assert "未切换" in a.task_command("/task new B")
        return chat(**kw)
    a.llm.chat = attempt
    a.chat("A")
    assert snapshot(a)["goal"] == "A"
    assert not a.session_store.suspended_tasks(a.current_session_id)


def test_compressed_task_returns_with_own_summary_only(start):
    a = start()
    a.task_command("/task set A")
    first = snapshot(a)
    a.history.extend([{"role": "user", "content": "Summary A773", "_meta": {"synthetic": "summary"}},
                      {"role": "assistant", "content": "ok"}])
    a._persist_history()
    a.task_command("/task new B")
    a.chat("B884")
    assert "A773" not in str(a.llm.seen_messages)
    a.task_command("/task switch " + first["id"])
    assert "A773" in str(a.history) and "B884" not in str(a.history)


def test_terminal_cwd_restored_per_task(start, tmp_path, monkeypatch):
    import tools.terminal as terminal
    a = start()
    a.task_command("/task set A")
    first = snapshot(a)
    directory = tmp_path / "existing"
    directory.mkdir()
    paths = []
    def shell(*args, cwd, **kwargs):
        paths.append(Path(cwd))
        return b"ok", b"", 0, "cmd", False, False
    monkeypatch.setattr(terminal, "_run_shell", shell)
    monkeypatch.setattr(terminal, "_read_back_cwd", lambda: str(directory) if len(paths) == 1 else None)
    monkeypatch.setattr(terminal.tasks, "note_descendants", lambda task: None)
    def run():
        a.llm.script.append(("terminal", {"command": "echo fixture"}))
        a.chat("go")
    run()
    a.task_command("/task new B")
    run()
    assert paths[0] != paths[1] and paths[1] == Path(workspace.active_dir())
    a.task_command("/task switch " + first["id"])
    run()
    assert paths[2] == directory
    directory.rename(tmp_path / "moved")
    run()
    assert len(paths) == 3 and "目录已失效" in str(a.history)


@pytest.mark.parametrize("archive", [False, True])
def test_suspended_transcript_follows_session(start, tmp_path, archive):
    from contextlib import closing
    import retention
    import sqlite3
    a = start()
    a.task_command("/task set A")
    a.chat("Orchid A773")
    a.task_command("/task new B")
    sid, store = a.current_session_id, a.session_store
    store.release_session_lock(sid, a._session_owner)
    if archive:
        path = retention.archive_sessions(store, [sid], str(tmp_path / "archive"))
        with closing(sqlite3.connect(path)) as conn:
            assert "A773" in conn.execute("SELECT history FROM suspended_tasks").fetchone()[0]
    else:
        assert store.delete_session(sid)
    assert not store.suspended_tasks(sid)


def test_task_history_not_recalled_from_plain_session(start):
    a = start()
    a.task_command("/task set A")
    a.chat("Orchid A773")
    a.reset()
    a.llm.seen_messages.clear()
    a.llm.script.append(("lookup_context", {"source": "history", "query": "Orchid"}))
    a.chat("Orchid")
    assert "A773" not in str(a.llm.seen_messages)


def test_invalid_switch_and_pause_keep_foreground(start):
    a = start()
    a.task_command("/task set A")
    first = snapshot(a)
    a.task_command("/task new B")
    second = snapshot(a)
    a.task_command("/task switch " + first["id"][:3])
    assert snapshot(a) == second
    a.control_session("pause")
    assert "未切换" in a.task_command("/task switch " + first["id"])
    assert snapshot(a) == second and a.llm.main_calls == 0


def test_task_cleanup_only_removes_foreground_files(start):
    a = start()
    a.task_command("/task set A")
    keep = Path(workspace.resolve("keep.txt"))
    keep.write_text("A")
    a.task_command("/task new B")
    remove = Path(workspace.resolve("remove.txt"))
    remove.write_text("B")
    assert workspace.listing() == [("remove.txt", 1)]
    assert workspace.clean() == (1, 1)
    assert keep.read_text() == "A" and not remove.exists()
    a.reset()
    workspace.clean()
    assert keep.read_text() == "A"
