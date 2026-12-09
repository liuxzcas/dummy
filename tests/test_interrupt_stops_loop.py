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
