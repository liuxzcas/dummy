"""
tests/test_interrupt_stops_loop.py — /p 打断必须**真的停下**工具循环

============ 为什么需要这个文件(2026-11-25 用户报障) ============
用户原话:「autopilot 模式下检测到 /p 打断后工具循环不停止，跳过打断继续执行。」

旧代码(core.py 打断处理段)的结构是:
    if interrupt_triggered:
        if self.autopilot:
            prompt = ""              # autopilot 恒为空
        ...
        self._backfill_pending_tool_calls(...)
        if prompt:                   # autopilot 下恒不成立
            continue
        self._persist_history()
    continue                         # ← 落到这里，循环照常往下跑

注释写的是"取消打断"，行为却是"继续执行"。普通模式下按 Enter 取消提示词
同样有此问题，只是被"给提示词 → continue 重开一轮"掩盖了。

现在的语义:检测到打断且用户没给新指令 → **终止循环、返回 INTERRUPTED_TEXT**。
本文件锁三件事:
1. autopilot 下打断 → chat() 真的返回,不再继续调 LLM
2. 中止时历史必须干净(tool_calls 与 tool 回复一一对应),否则 resume 会 400
3. 中止时必须落库(内存与磁盘一致),并清掉输入源残留
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import core  # noqa: E402
from conftest import ScriptedLLM, pairing_ok, _Msg  # noqa: E402
from session_store import INTERRUPTED_TEXT  # noqa: E402
from tools import create_default_registry  # noqa: E402

# ============ 本文件的工具调用不真跑 shell(2026-12-09) ============
# 这些测试只关心工具循环 / 打断 / 历史配对,不关心命令输出。
# 真跑 git-bash 每条要 1.02 秒(Windows 冷启动),纯浪费。
# 替身见 tests/conftest.py::install_fake_terminal —— 它保留 command 参数,
# 所以断言"调用方传了什么"依然有效。
pytestmark = pytest.mark.usefixtures("fast_tools")


pytestmark = pytest.mark.core   # 测试分组见 pytest.ini


class _MultiToolLLM(ScriptedLLM):
    """一次响应里返回**多个** tool_call 的假 LLM。

    为什么需要它:ScriptedLLM 每条脚本只吐一个 tool_call。而"打断后同批
    剩余工具要补占位"这个缺口只在 N>1 时存在 —— 第 1 个由 except 分支补,
    后面的全靠 _backfill_pending_tool_calls。用单调用测等于没测。
    """

    def __init__(self, batch, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.batch = list(batch)     # [(name, args), ...] 一次全给
        self._sent = False

    def chat(self, messages, tools=None, temperature=0.7, max_tokens=4096):
        self.seen_messages.append(list(messages))
        if not tools:
            self.bypass_calls += 1
            return _Msg(content=self.bypass_text)
        self.main_calls += 1
        if not self._sent:
            self._sent = True
            from conftest import _TC
            return _Msg(tool_calls=[_TC(i + 1, n, json.dumps(a))
                                    for i, (n, a) in enumerate(self.batch)])
        return _Msg(content=self.final_text)


def _make_agent(llm):
    agent = core.DummyAgent(llm, create_default_registry())
    agent.tools.set_confirm_provider(lambda prompt: "y")   # autopilot 之外的确认
    return agent


def test_autopilot_interrupt_returns_immediately(monkeypatch):
    """autopilot 下 /p 打断 → chat() 立刻返回 INTERRUPTED_TEXT。

    旧行为:循环继续,LLM 被再次调用(main_calls 会继续增长),永不 return。
    """
    llm = ScriptedLLM([("terminal", {"command": "echo A"}),
                       ("terminal", {"command": "echo B"})])
    agent = _make_agent(llm)
    agent.autopilot = True
    # 第一次检查点就报打断
    agent._drain_interrupt = lambda: True

    result = agent.chat("测试")

    assert result == INTERRUPTED_TEXT, result
    # 关键:LLM 只被调用一次。若循环没停,脚本会继续吐第二个 tool_call
    assert llm.main_calls == 1, f"循环没停,LLM 被调用 {llm.main_calls} 次"


def test_history_pairing_clean_after_interrupt(monkeypatch):
    """中止后历史必须合法:每个 tool_call 都有对应 tool 回复。

    否则下一次发 API 会 400 insufficient tool messages。
    """
    llm = ScriptedLLM([("terminal", {"command": "echo A"})])
    agent = _make_agent(llm)
    agent.autopilot = True
    agent._drain_interrupt = lambda: True

    agent.chat("测试")

    ok, why = pairing_ok(agent.history)
    assert ok, why


def test_unexecuted_tools_get_semantic_placeholder(monkeypatch):
    """同批里**排在后面的**工具要补 SKIPPED_TEXT,不是通用的"结果缺失"。

    ============ 为什么必须断言"哪一段文本" ============
    历史配对有**两层兜底**:
      · _backfill_pending_tool_calls → SKIPPED_TEXT(语义化:"用户叫停,没执行,
        可以安全重试")
      · chat() finally 里的 _repair_history → repair_tool_pairing
        → MISSING_TOOL_REPLY("结果缺失",不知道发生了什么)
    所以只断言"有没有回复"测不出 backfill 是否工作 —— 删掉它,
    第二层会把配对补齐,测试照样绿(变异测试实测漏网)。
    真正该锁的是**提示语不同**:SKIPPED_TEXT 告诉模型"可以放心重做",
    MISSING_TOOL_REPLY 只告诉它"结果没了"。前者才符合打断的语义。
    """
    from core import InterruptSignal
    from session_store import SKIPPED_TEXT

    # 同一批返回两个 tool_call
    llm = _MultiToolLLM([("terminal", {"command": "echo A"}),
                         ("terminal", {"command": "echo B"})])
    agent = _make_agent(llm)
    agent.autopilot = True

    def confirm_then_interrupt(prompt):
        raise InterruptSignal()

    agent.tools.set_confirm_provider(confirm_then_interrupt)
    agent._drain_interrupt = lambda: False

    agent.chat("测试")

    declared = [tc["id"] for m in agent.history if m.get("role") == "assistant"
                for tc in (m.get("tool_calls") or [])]
    tool_msgs = [m for m in agent.history if m.get("role") == "tool"]
    assert len(declared) == 2, f"前置条件:同批应有 2 个 tool_call,实际 {declared}"
    assert [m["tool_call_id"] for m in tool_msgs] == declared
    # 两个都必须是语义化占位(第 1 个由 except 分支补,第 2 个靠 backfill)
    for m in tool_msgs:
        assert m["content"] == SKIPPED_TEXT, (
            f"{m['tool_call_id']} 的占位文案不对(应可安全重试):{m['content'][:50]}")
    ok, why = pairing_ok(agent.history)
    assert ok, why


def test_history_persisted_on_interrupt(monkeypatch):
    """中止时内存历史必须落库 —— 否则 resume 读到的是半轮。"""
    llm = ScriptedLLM([("terminal", {"command": "echo A"})])
    agent = _make_agent(llm)
    agent.autopilot = True
    agent._drain_interrupt = lambda: True

    agent.chat("测试")

    assert agent.current_session_id, "应该已创建会话"
    loaded = agent.session_store.load_history(agent.current_session_id)
    assert loaded, "磁盘上应有历史"
    mem_n = len([m for m in agent.history if m.get("role") != "system"])
    disk_n = len([m for m in loaded if m.get("role") != "system"])
    assert disk_n == mem_n, f"内存 {mem_n} 条 vs 磁盘 {disk_n} 条"


def test_input_source_drained(monkeypatch):
    """中止时要清输入源残留,否则下一轮会被"幽灵 /p"反复触发。

    drain 由 chat() 外层的 finally 统一负责(轮末最后一道保险),
    所以这里验的是"中止路径也走到了 finally",而不是"返回前手动调了一次"。
    """
    llm = ScriptedLLM([("terminal", {"command": "echo A"})])
    agent = _make_agent(llm)
    agent.autopilot = True
    agent._drain_interrupt = lambda: True

    drained = {"n": 0}
    real_drain = agent._input_source.drain

    def spy():
        drained["n"] += 1
        real_drain()

    monkeypatch.setattr(agent._input_source, "drain", spy)
    result = agent.chat("测试")

    assert result == INTERRUPTED_TEXT, "前置条件:本轮确实被中止"
    assert drained["n"] >= 1, "中止路径也必须走轮末 drain(finally)"


def test_history_tail_closed_after_interrupt(monkeypatch):
    """中止后历史不能停在 role="tool" —— 下一句 user 接上去就违反角色交替。

    Gemini/Claude 这类严格 provider 会据此幻觉续写、忽略前文。
    close_interrupted_tool_sequence 专为此存在,但原来只在 _append_user_turn
    里调用,打断路径根本没有走到(实测发现)。
    """
    llm = ScriptedLLM([("terminal", {"command": "echo A"})])
    agent = _make_agent(llm)
    agent.autopilot = True
    agent._drain_interrupt = lambda: True

    agent.chat("测试")

    assert agent.history[-1].get("role") != "tool", (
        f"历史停在 tool 上:{agent.history[-1].get('content')[:60]}")


def test_interrupted_text_not_in_history(monkeypatch):
    """INTERRUPTED_TEXT 是给 main 的返回标记,不能写进历史当模型发言。

    否则 resume 时模型会以为自己说过这句话。
    """
    llm = ScriptedLLM([("terminal", {"command": "echo A"})])
    agent = _make_agent(llm)
    agent.autopilot = True
    agent._drain_interrupt = lambda: True

    agent.chat("测试")

    assert not any(INTERRUPTED_TEXT in str(m.get("content"))
                   for m in agent.history), "中止标记被当成模型发言写进了历史"


def test_history_legal_for_next_turn(monkeypatch):
    """中止后再来一轮对话,历史必须仍然合法(这是用户真实会遇到的情形)。"""
    llm = ScriptedLLM([("terminal", {"command": "echo A"})])
    agent = _make_agent(llm)
    agent.autopilot = True
    agent._drain_interrupt = lambda: True
    agent.chat("第一轮")

    # 用户接着说话:不打断,正常跑完
    agent._drain_interrupt = lambda: False
    agent.chat("第二轮")

    ok, why = pairing_ok(agent.history)
    assert ok, why
    # 角色交替:不允许出现 tool 紧跟 user
    roles = [m.get("role") for m in agent.history if m.get("role") != "system"]
    for i in range(len(roles) - 1):
        assert not (roles[i] == "tool" and roles[i + 1] == "user"), \
            f"第 {i} 条 tool 后面直接跟了 user:{roles[max(0,i-1):i+3]}"


def test_no_interrupt_still_runs_normally(monkeypatch):
    """没有打断时必须照常跑完 —— 别把"停下"写成"一律停"。"""
    llm = ScriptedLLM([("terminal", {"command": "echo A"})])
    agent = _make_agent(llm)
    agent.autopilot = True
    agent._drain_interrupt = lambda: False

    result = agent.chat("测试")

    assert result != INTERRUPTED_TEXT
    assert llm.main_calls >= 2, "应该至少再来一轮收尾"


@pytest.mark.usefixtures("fast_tools")
@pytest.mark.parametrize("answer", ["n", "基线有误", "/p"])
def test_batch_results_survive_plan_gate_and_interrupt(monkeypatch, answer):
    import interaction_mode as mode
    llm = _MultiToolLLM([("terminal", {"command": "echo first"}),
                         ("terminal", {"command": "echo second"})])
    agent = _make_agent(llm)
    agent.autopilot = True
    agent._drain_interrupt = lambda: False
    monkeypatch.setattr(agent.turn_context, "plan_state", lambda: {"steps": []})
    monkeypatch.setattr(agent.turn_context, "plan_gate_pending", lambda: ["基线"])
    monkeypatch.setattr(agent.turn_context, "build_plan_context", lambda: None)
    monkeypatch.setattr(core, "read_plain", lambda *args, **kw: answer)
    old = mode.get()
    mode.set("b", source="test")
    try:
        result = agent.chat("检查分支")
    finally:
        mode.set(old, source="test")
    assert (result == INTERRUPTED_TEXT) == (answer == "/p")
    for history in (agent.history, agent.session_store.load_history(agent.current_session_id)):
        assert pairing_ok(history)[0]
        assert [m["content"] for m in history if m["role"] == "tool"] == ["first", "second"]
        if answer != "/p":
            assert any(m.get("_meta", {}).get("synthetic") == "plan_gate" for m in history)


@pytest.mark.usefixtures("fast_tools")
@pytest.mark.parametrize("limit", [4, 100])
def test_budget_keeps_real_result_in_next_request(limit):
    expected = [f"result-{i}" for i in range(limit // 2 + 1)]
    llm = ScriptedLLM([("terminal", {"command": f"echo {value}"}) for value in expected])
    agent = _make_agent(llm)
    agent.max_tool_turns = limit
    agent.autopilot = True
    agent._drain_interrupt = lambda: False
    agent.chat("检查分支")
    sent = next(msgs for msgs in llm.seen_messages if any(
        str(m.get("content", "")).startswith("[预算]") for m in msgs))
    assert pairing_ok(sent)[0]
    assert [m["content"] for m in sent if m["role"] == "tool"] == expected
    from session_store import INTERRUPT_CLOSE_TEXT
    assert not any(m.get("content") == INTERRUPT_CLOSE_TEXT for m in sent)


@pytest.mark.parametrize("phase", ["before", "running", "unknown", "returned", "normal"])
@pytest.mark.parametrize("auto", [False, True])
def test_m1_interrupt_preserves_execution_facts(monkeypatch, tmp_path, phase, auto):
    """V19 / V04：只替换底层命令，检查摘要、落库、恢复及下一次模型请求。"""
    import tools.terminal as terminal
    from session_store import SKIPPED_TEXT, INTERRUPTED_RESULT_NOTE
    from tools.tasks import TaskRegistry

    started = []
    registry = TaskRegistry()
    monkeypatch.setattr(terminal, "tasks", registry)
    monkeypatch.setattr(terminal, "_read_back_cwd", lambda: None)
    snapshots = []

    def read_followup(prompt, agent):
        snapshots.append(agent.session_store.load_history(agent.current_session_id))
        return ""

    monkeypatch.setattr(core, "read_plain", read_followup)

    def shell(*args, **kwargs):
        if phase == "unknown":
            raise core.InterruptSignal()
        started.append(len(started) + 1)
        return (f"output-{started[-1]}".encode(), b"warning", 0, "git-bash",
                False, phase == "running")

    def confirm(prompt):
        if phase == "before":
            raise core.InterruptSignal()
        return "y"

    monkeypatch.setattr(terminal, "_run_shell", shell)
    llm = _MultiToolLLM([("terminal", {"command": "echo A"}),
                         ("terminal", {"command": "echo B"})])
    agent = _make_agent(llm)
    agent.memory_extractor.log_path = str(tmp_path / "memory.jsonl")
    agent.autopilot = auto
    agent.tools.set_confirm_provider(confirm)
    agent._drain_interrupt = lambda: phase == "returned" and bool(started)
    answer = agent.chat("test")
    assert (answer == INTERRUPTED_TEXT) == (phase != "normal")
    assert len(started) == {"before": 0, "running": 1, "unknown": 0,
                            "returned": 1, "normal": 2}[phase]
    sid = agent.current_session_id
    store = agent.session_store
    summary = agent.turn_context.runs
    assert len(summary) == 2
    saved = store.load_history(sid)
    store.release_session_lock(sid, agent._session_owner)
    followup = ScriptedLLM([])
    resumed = _make_agent(followup)
    resumed.session_store = store
    resumed.memory_extractor.log_path = str(tmp_path / "memory.jsonl")
    assert resumed.resume_session(sid)
    recovered = list(resumed.history)
    if phase in ("running", "unknown"):
        # Q02：执行结果不明时先核实，不能直接请求模型或重放命令。
        pending, = store.runtime_snapshot(sid)["pending"]
        before = list(started)
        assert "/resolve " + pending[0] in resumed.chat("刚才运行了吗？")
        assert not followup.seen_messages and started == before
        resumed.control_session("resolve " + pending[0])
        assert not store.runtime_snapshot(sid)["pending"]
        assert not followup.seen_messages and started == before
    resumed.chat("刚才运行了吗？")
    sent = next(batch for batch in followup.seen_messages
                if any(m.get("role") == "tool" for m in batch))

    if phase != "normal":
        assert len(snapshots) == (0 if auto else 1)
    for history in (agent.history, saved, recovered, sent, *snapshots):
        assert pairing_ok(history)[0]
        first, second = [m["content"] for m in history if m["role"] == "tool"]
        if phase == "normal":
            assert "output-2" in second
        else:
            assert second == SKIPPED_TEXT
            assert "未开始" in summary[1].outcome
        if phase == "before":
            assert first == SKIPPED_TEXT and "确认" in summary[0].outcome
        elif phase in ("running", "unknown"):
            assert first.startswith("[结果未知]") and "安全地重新调用" not in first
            assert "结果未知" in summary[0].outcome
            if phase == "running":
                assert "output-1" in first and "warning" in first and "部分输出" in first
                assert "output-1" in summary[0].outcome
                assert registry.all_tasks()[0].status == "interrupted"
            else:
                assert "是否开始" in first
        else:
            assert "output-1" in first and "output-1" in summary[0].outcome
            assert (INTERRUPTED_RESULT_NOTE in first) == (phase == "returned")


def _busy_input(agent, text="/p"):
    listener = agent._interrupt_listener
    with listener._lock:
        listener._buffer += text + "\n"


@pytest.mark.parametrize("auto", [False, True])
@pytest.mark.parametrize("when", ["model", "retry", "queued", "confirm", "batch"])
def test_m2_stop_blocks_next_action(monkeypatch, tmp_path, auto, when):
    """V23：记录停止到达时点和实际启动，不依赖最终回复措辞。"""
    import tools.terminal as terminal
    from session_store import SKIPPED_TEXT
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    monkeypatch.setattr(core, "read_plain", lambda *args, **kw: "")
    monkeypatch.setattr(terminal, "_read_back_cwd", lambda: None)
    monkeypatch.setattr(terminal, "tasks", terminal.tasks.__class__())
    batch = [("terminal", {"command": "echo first"}),
             ("terminal", {"command": "echo second"})]
    llm = ScriptedLLM([batch[0], batch[0]]) if when == "retry" else _MultiToolLLM(batch)
    agent = _make_agent(llm)
    agent.autopilot = auto
    agent.memory_extractor.log_path = str(tmp_path / "memory.jsonl")
    dispatched, started = [], []
    chat = llm.chat
    dispatch = agent.tools.dispatch

    def model(*args, **kwargs):
        msg = chat(*args, **kwargs)
        if kwargs.get("tools") and msg.tool_calls:
            if when == "model":
                _busy_input(agent)
            if when == "queued":
                _busy_input(agent, "note")
                _busy_input(agent)
            if when == "retry" and llm.main_calls == 2:
                _busy_input(agent)
        return msg

    def observe_dispatch(name, arguments):
        dispatched.append(arguments["command"])
        return dispatch(name, arguments)

    def approve(prompt):
        if when == "confirm":
            _busy_input(agent)
        return "y"

    def shell(*args, **kwargs):
        started.append(True)
        return b"first-output", b"", 1 if when == "retry" else 0, "git-bash", False, False

    llm.chat = model
    agent.tools.dispatch = observe_dispatch
    agent.tools.set_confirm_provider(approve)
    monkeypatch.setattr(terminal, "_run_shell", shell)
    if when == "batch":
        # 在第一个工具的检查点 A 之后、第二个工具派发之前插入停止。
        persist = agent._persist_history

        def after_save():
            persist()
            if agent.history[-1]["role"] == "tool" and len(started) == 1:
                _busy_input(agent)
        agent._persist_history = after_save

    assert agent.chat("test") == INTERRUPTED_TEXT
    allow_first = when in ("batch", "retry")
    assert len(started) == int(allow_first)
    assert len(dispatched) == int(allow_first or when == "confirm")
    for history in (agent.history, agent.session_store.load_history(agent.current_session_id)):
        assert pairing_ok(history)[0]
        first, second = [m["content"] for m in history if m["role"] == "tool"]
        assert second == SKIPPED_TEXT
        if allow_first:
            assert "first-output" in first
        else:
            assert first == SKIPPED_TEXT
    assert agent.chat("new turn") != INTERRUPTED_TEXT
    assert len(started) == int(allow_first)
