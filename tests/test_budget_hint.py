"""
tests/test_budget_hint.py — 预算提醒(2026-12-03)

============ 为什么(实测) ============
logs/conversation_20261203_175033.json:模型做完了第 21/22/23 课,
全躺在 garage/cw/out/ 里,轮次用尽时交付目录 D:\\ja\\单片机 是空的。

根因不是"不会交付",而是**它不知道已经用了几轮** —— prompt 写了
"最多 100 轮",但这个数字对模型来说没有参照:它没法算出"现在第 60 轮,
只剩 40 轮做 3 课做不完"。

所以过半时必须把**实际进度**告诉它,并明确"优先交付已完成的"。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import core  # noqa: E402
from conftest import ScriptedLLM, _Msg, _TC  # noqa: E402
from tools import create_default_registry  # noqa: E402

# 测预算时不能让无人回答的交互确认抛出异常，触发未决行动保护。
pytestmark = [pytest.mark.core, pytest.mark.usefixtures("fast_tools")]


class _ToolForeverLLM(ScriptedLLM):
    """每轮都要求调工具,永远不给最终文本 —— 逼 agent 跑满轮次。"""

    def __init__(self):
        super().__init__()
        self._n = 0

    def chat(self, messages, tools=None, temperature=0.7, max_tokens=4096):
        self.seen_messages.append(list(messages))
        if not tools:                      # 旁路调用
            self.bypass_calls += 1
            return _Msg(self.bypass_text)
        self.main_calls += 1
        self._n += 1
        return _Msg("", tool_calls=[_TC(self._n, "terminal",
                                        '{"command": "echo hi"}')])


def _agent(monkeypatch, tmp_path):
    real = core.SessionStore
    monkeypatch.setattr(core, "SessionStore",
                        lambda *a, **k: real(db_path=str(tmp_path / "h.db")))
    return core.DummyAgent(_ToolForeverLLM(), create_default_registry())


def _hints(agent):
    return [m for m in agent.history
            if m.get("role") == "user" and "[预算]" in str(m.get("content"))]


def test_budget_hint_fires_at_half(monkeypatch, tmp_path):
    """跑到一半时,历史里要出现一条带实际进度的预算提醒。"""
    agent = _agent(monkeypatch, tmp_path)
    agent.max_tool_turns = 4          # 缩小,免得真跑 50 轮
    agent.chat("干活")

    hints = _hints(agent)
    assert len(hints) == 1, f"应该恰好提醒一次,实际 {len(hints)}"
    text = hints[0]["content"]
    assert "/4" in text, f"要给实际进度,不能只说上限:{text}"
    assert "交付" in text


def test_budget_hint_only_once(monkeypatch, tmp_path):
    """同一次 chat 只提醒一次 —— 否则后半程每轮都刷。"""
    agent = _agent(monkeypatch, tmp_path)
    agent.max_tool_turns = 6
    agent.chat("干活")
    assert len(_hints(agent)) == 1


def test_budget_hint_resets_per_chat(monkeypatch, tmp_path):
    """新的一轮重新算 —— 不能因为上次提醒过就不再提醒。"""
    agent = _agent(monkeypatch, tmp_path)
    agent.max_tool_turns = 4
    agent.chat("第一次")
    assert len(_hints(agent)) == 1
    agent.chat("第二次")
    assert len(_hints(agent)) == 2, "第二次 chat 也该有自己的提醒"


def test_no_hint_when_task_ends_early(monkeypatch, tmp_path):
    """任务很快结束就别提预算 —— 那是噪音。"""
    agent = core.DummyAgent(ScriptedLLM(final_text="做完了"),
                            create_default_registry())
    agent.chat("简单任务")
    assert _hints(agent) == []


def test_prompt_states_budget_rule():
    """prompt 里要有预算说明 —— 光有代码提醒不够,计划阶段就得知道。"""
    import prompt
    sp = prompt.build_system_prompt(["terminal"])
    assert "100" in sp
    assert "交付" in sp
