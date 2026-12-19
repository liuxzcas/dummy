"""M2：在真实派发边界注入停止，验证实际副作用及确认返回后的复核。"""
from threading import Event

import pytest

import core
from input_source import ListenerSource
from tools import create_default_registry
from tools.registry import InterruptSignal, ToolRegistry, check_before_action

pytestmark = pytest.mark.core


def test_stop_behind_notes_keeps_order_and_incomplete_line(monkeypatch):
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    listener = core._InterruptListener()
    listener._buffer = "note\n/p\ncorrection\n／p\nunfinished"
    src = ListenerSource(listener)
    assert listener.peek_interrupt() and src.poll()
    assert src.poll() and not src.poll()
    assert (src.take(), src.take()) == ("note", "correction")
    assert listener._buffer == "unfinished"


@pytest.mark.parametrize("timeout", [None, 2])
def test_guard_in_handler_and_no_cross_call_leak(timeout):
    stop = Event()
    ran = []
    reg = ToolRegistry()
    reg.set_dispatch_probe(stop.is_set)

    def handler():
        stop.set()
        check_before_action()
        ran.append(1)

    reg.register(name="probe", handler=handler, parameters={}, description="test", timeout=timeout)
    with pytest.raises(InterruptSignal) as err:
        reg.dispatch("probe", {})
    assert err.value.phase == "before" and not ran
    check_before_action()


def test_expired_worker_cannot_use_late_approval():
    release, ended = Event(), Event()
    ran = []
    reg = ToolRegistry()

    def handler(_confirm):
        try:
            if _confirm("confirm") == "y":
                ran.append(1)
        finally:
            ended.set()

    def approve(prompt):
        release.wait(5)
        return "y"

    reg.register(name="late", handler=handler, parameters={}, description="test",
                 confirm=True, timeout=0.2)
    reg.set_confirm_provider(approve)
    try:
        result = reg.dispatch("late", {})
        assert "超时" in result
    finally:
        release.set()
    assert ended.wait(5) and not ran


@pytest.mark.parametrize("name", ["write_file", "edit_file"])
def test_late_stop_prevents_real_file_commit(tmp_path, monkeypatch, name):
    from tools import edit_file, write_file
    import workspace

    target = tmp_path / "draft.txt"
    target.write_text("original", encoding="utf8")
    monkeypatch.setattr(workspace, "is_inside_project", lambda path: True)
    stop = Event()
    registry = create_default_registry()
    registry.set_dispatch_probe(stop.is_set)
    registry.set_confirm_provider(lambda prompt: "y")

    def late_preview(*args, **kwargs):
        stop.set()
        return True

    if name == "write_file":
        monkeypatch.setattr(write_file, "_show_diff", late_preview)
        args = {"path": str(target), "content": "replacement"}
    else:
        monkeypatch.setattr(edit_file, "_show_edit_preview", late_preview)
        args = {"path": str(target), "old_string": "original", "new_string": "replacement"}
    with pytest.raises(InterruptSignal) as err:
        registry.dispatch(name, args)
    assert err.value.phase == "before"
    assert target.read_text(encoding="utf8") == "original"
    assert list(tmp_path.glob("*.hermes-tmp")) == []


def test_stop_during_shell_preparation_does_not_spawn(monkeypatch):
    from tools import terminal
    stop = Event()
    registry = create_default_registry()
    registry.set_dispatch_probe(stop.is_set)
    registry.set_confirm_provider(lambda prompt: "y")
    monkeypatch.setattr(terminal, "tasks", terminal.tasks.__class__())
    original = terminal._marked_command

    def prepare(*args, **kw):
        cmd = original(*args, **kw)
        stop.set()
        return cmd

    monkeypatch.setattr(terminal, "_marked_command", prepare)
    monkeypatch.setattr(terminal.subprocess, "Popen", lambda *a, **k: pytest.fail("unexpected spawn"))
    with pytest.raises(InterruptSignal) as err:
        registry.dispatch("terminal", {"command": "echo test"})
    assert err.value.phase == "before"


@pytest.mark.parametrize("tool,args", [
    ("terminal", {"command": "echo first"}),
    ("write_file", {"path": "old.txt", "content": "overwrite"}),
])
def test_revision_during_confirmation_invalidates_old_request(tmp_path, monkeypatch, tool, args):
    import tools.terminal as terminal
    from conftest import ScriptedLLM, pairing_ok
    from session_store import SKIPPED_TEXT

    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    old = tmp_path / "old.txt"
    old.write_text("original", encoding="utf8")
    if tool == "write_file":
        args = dict(args, path=str(old))
    llm = ScriptedLLM([(tool, args)])
    agent = core.DummyAgent(llm, create_default_registry())
    agent.autopilot = False
    agent.memory_extractor.log_path = str(tmp_path / "memory.jsonl")
    revision = "可以，但换成另一份名单，先不要执行"
    answers = iter([revision, "n"])
    monkeypatch.setattr(core, "read_plain", lambda *a, **k: next(answers))
    monkeypatch.setattr(terminal, "_run_shell", lambda *a, **k: pytest.fail("old action started"))
    agent.chat("test")
    assert old.read_text(encoding="utf8") == "original"
    assert pairing_ok(agent.history)[0]
    assert [m["content"] for m in agent.history if m["role"] == "tool"] == [SKIPPED_TEXT]
    assert any(m.get("role") == "user" and m["content"] == revision
               for batch in llm.seen_messages for m in batch)


def test_approval_then_stop_cannot_change_target(monkeypatch, tmp_path):
    target = tmp_path / "notes.txt"
    target.write_text("original", encoding="utf8")
    stopped = Event()
    registry = create_default_registry()
    registry.set_dispatch_probe(stopped.is_set)

    def confirm(prompt):
        stopped.set()
        return "y"

    registry.set_confirm_provider(confirm)
    with pytest.raises(InterruptSignal) as err:
        registry.dispatch("write_file", {"path": str(target), "content": "new"})
    assert err.value.phase == "before"
    assert target.read_text(encoding="utf8") == "original"
