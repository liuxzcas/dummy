"""M3：用真实监听循环和可控的模型停顿点验证输入去向。"""
import queue
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import core
from conftest import ScriptedLLM, pairing_ok
from tools import create_default_registry
from session_store import INTERRUPTED_TEXT

pytestmark = pytest.mark.core


class Keyboard:
    def __init__(self):
        self.keys = queue.Queue()

    def kbhit(self):
        return not self.keys.empty()

    def getwch(self):
        return self.keys.get_nowait()

    def submit(self, line):
        for key in line + "\r":
            self.keys.put(key)


@pytest.fixture
def busy(tmp_path, monkeypatch):
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    monkeypatch.setattr(core, "read_plain", lambda *a, **kw: "")
    keyboard = Keyboard()
    echoes = []
    llm = ScriptedLLM([("terminal", {"command": "echo obsolete"})])
    agent = core.DummyAgent(llm, create_default_registry())
    agent.memory_extractor.log_path = str(tmp_path / "memory.jsonl")
    listener = agent._interrupt_listener
    listener._msvcrt = keyboard
    listener._echo_raw = echoes.append
    poller = threading.Thread(target=listener._poll_loop, daemon=True)
    poller.start()
    calls = []
    agent.tools.dispatch = lambda *args: calls.append(args) or "result"
    try:
        yield agent, keyboard, echoes, calls
    finally:
        listener._stop = True
        poller.join(2)
        assert not poller.is_alive()


def wait_feedback(echoes, expected):
    import time
    until = time.monotonic() + 2
    while time.monotonic() < until:
        if expected in "".join(echoes):
            return
        time.sleep(.01)
    pytest.fail(f"missing feedback: {expected!r}, got {echoes!r}")


@pytest.mark.parametrize("auto", [False, True])
@pytest.mark.parametrize("tool", [False, True])
def test_busy_stop_before_model_release(busy, auto, tool):
    agent, keyboard, echoes, calls = busy
    agent.autopilot = auto
    if not tool:
        agent.llm.script = []
    entered, release = threading.Event(), threading.Event()
    chat = agent.llm.chat

    def blocked(**kwargs):
        if kwargs.get("tools"):
            entered.set()
            assert release.wait(6)
        return chat(**kwargs)

    agent.llm.chat = blocked
    with ThreadPoolExecutor(1) as worker:
        result = worker.submit(agent.chat, "开始")
        try:
            assert entered.wait(3)
            keyboard.submit("第一条")
            keyboard.submit("/p")
            keyboard.submit("第二条")
            keyboard.submit("/p")
            keyboard.submit("/status")
            wait_feedback(echoes, "已限制后续派发")
            wait_feedback(echoes, "当前阶段")
            assert not result.done()
        finally:
            release.set()
        assert result.result(5) == INTERRUPTED_TEXT
    assert not calls
    assert agent.pending_input() == ["第一条", "第二条"]
    assert pairing_ok(agent.history)[0]
    assert not any(m.get("content") == "第二条" for m in agent.history)
    agent.llm.script = []
    assert agent.chat("下一轮") != INTERRUPTED_TEXT
    assert agent.pending_input() == ["第一条", "第二条"]


@pytest.mark.parametrize("tool", [False, True])
def test_busy_notes_replace_stale_proposal_and_reach_model_once(busy, tool):
    agent, keyboard, echoes, calls = busy
    if not tool:
        agent.llm.script = []
    original = agent.llm.chat
    requests = []

    def model(**kwargs):
        if kwargs.get("tools"):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                keyboard.submit("要求一")
                keyboard.submit("要求二")
                wait_feedback(echoes, "要求二\n[已收到补充")
        return original(**kwargs)

    agent.llm.chat = model
    agent.chat("开始")
    assert not calls
    assert requests[1][-1]["content"] == "要求一\n要求二"
    assert requests[1][-1]["role"] == "user"
    assert pairing_ok(requests[1])[0]
    assert not agent.pending_input()


def test_status_does_not_cancel_tool(busy):
    agent, keyboard, echoes, calls = busy
    original = agent.llm.chat

    def model(**kwargs):
        if kwargs.get("tools") and not calls:
            keyboard.submit("/status")
            wait_feedback(echoes, "当前阶段：等待模型回复")
        return original(**kwargs)

    agent.llm.chat = model
    agent.chat("开始")
    assert len(calls) == 1
    assert "/status" not in str(agent.history[1:])


def test_local_inbox_is_scoped_and_requires_send(busy):
    import main
    agent, _, _, _ = busy
    agent._ensure_session()
    source = agent._input_source.busy
    source.begin(agent.current_session_id)
    source.submit("y")
    source.submit("/reset")
    source.finish()
    sid = agent.current_session_id
    agent.current_session_id = "other"
    assert not agent.pending_input()
    agent.current_session_id = sid
    assert main.handle_inbox_command(agent, "/inbox") is None
    assert main.handle_inbox_command(agent, "/inbox send") == "y\n/reset"
    assert not agent.pending_input()


def test_foreground_status_never_approves(busy, monkeypatch):
    agent, _, _, _ = busy
    agent.autopilot = False
    answers = iter(["/status", "n"])
    monkeypatch.setattr(core, "read_plain", lambda *a: next(answers))
    assert agent._make_confirm()("确认？") == "n"


@pytest.mark.parametrize("stage", ["context", "tool"])
def test_stop_while_waiting_on_other_work(busy, monkeypatch, stage):
    agent, keyboard, echoes, calls = busy
    agent.autopilot = True

    def block(*args):
        keyboard.submit("/status")
        wait_feedback(echoes, "准备上下文" if stage == "context" else "处理工具 terminal")
        keyboard.submit("/p")
        wait_feedback(echoes, "已限制后续派发")
        return "already completed"

    if stage == "context":
        monkeypatch.setattr(agent, "_inject_memories", block)
    else:
        agent.tools.dispatch = block
    assert agent.chat("test") == INTERRUPTED_TEXT
    assert pairing_ok(agent.history)[0]
    if stage == "context":
        assert agent.llm.main_calls == 0
    else:
        assert any("already completed" in str(m.get("content")) for m in agent.history)
        assert agent.llm.main_calls == 1


def test_redirect_does_not_send_stopped_notes(busy, monkeypatch):
    agent, keyboard, echoes, calls = busy
    agent.autopilot = False
    monkeypatch.setattr(core, "read_plain", lambda *a, **k: "只说明情况")
    original = agent.llm.chat

    def model(**kwargs):
        if kwargs.get("tools") and not agent.llm.main_calls:
            for text in ["第一条", "y", "/p", "第三条", "/status"]:
                keyboard.submit(text)
            wait_feedback(echoes, "当前阶段")
        return original(**kwargs)

    agent.llm.chat = model
    assert agent.chat("test") != INTERRUPTED_TEXT
    assert agent.pending_input() == ["第一条", "y", "第三条"]
    assert not calls
    assert any(m.get("content") == "只说明情况" for m in agent.history)
    assert all("第一条" not in str(m.get("content")) for m in agent.history)


def test_notes_at_budget_limit_are_retained(busy):
    agent, keyboard, echoes, calls = busy
    agent.max_tool_turns = 1
    original = agent.llm.chat

    def model(**kwargs):
        if kwargs.get("tools"):
            keyboard.submit("改用另一张表")
            wait_feedback(echoes, "已收到补充")
        return original(**kwargs)

    agent.llm.chat = model
    assert agent.chat("test") == INTERRUPTED_TEXT
    assert agent.pending_input() == ["改用另一张表"]
    assert not calls
