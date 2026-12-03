"""
tests/test_plan_gate.py — 计划「推断」检查点(按 A/B 模式处理)

============ 解决什么问题(2026-12-01 用户提出) ============
用户原话:「自己都问出了拿不准的、需要和用户确认的问题了,结果不知道出于
什么理由没有选择停工具轮,而是直接跑下一轮工具了,导致自己臆想的东西
被当作确证。」

实测(conversation_20261201_194600.json #240):模型读了模板前几段就判定
"模板里没有教学反思栏",写进计划当成事实,基于它做了 45 轮改造。
它问了 —— 但问的是"我的方案行不行",不是"我读到的是真的吗"。

============ 两种模式 ============
A 标注不阻塞:摆出推断,继续执行(可 /p 打断)
B 标注并等待:摆出推断,等用户回一句

============ 本文件锁的约束 ============
1. 计划里有「推断」才触发;没有就不打扰
2. 一个会话只触发一次(否则每改一次计划就打断一次)
3. 不判断推断对不对 —— 只把模型自己写的原样摆出来
4. B 模式下用户输入说明 → 追加进历史,让模型下一轮能看到
5. B 模式下用户输入 n → 中止本轮
6. A 模式绝不阻塞
"""

import io
import contextlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import core  # noqa: E402
import interaction_mode as M  # noqa: E402
import turn_context as tc  # noqa: E402
import workspace  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini

SID = "aaaabbbb"

PLAN_WITH_INFER = """## 目标
给教案加教学反思栏

## 读到的
- 模板有 4 个表（来源：tpl_struct.txt 第 1-3 行）

## 推断
- 模板里没有教学反思栏（只看了前几段，未扫完 107 段）
- 应加独立 2 列表格

## 步骤
1. [判据: 命令: v.py 退出码 0] 改生成器
"""

PLAN_NO_INFER = """## 读到的
- 模板有 4 个表

## 步骤
1. [判据: 命令: x] 干活
"""


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "ensure", lambda: str(tmp_path))
    monkeypatch.setattr(workspace, "GARAGE_DIR", str(tmp_path))
    workspace.set_plan_session(SID)
    M.set(M.DEFAULT_MODE, source="test")
    yield
    workspace.set_plan_session(None)
    M.set(M.DEFAULT_MODE, source="test")


def _agent(mode="a", answer="", plan=PLAN_WITH_INFER):
    """造一个只够跑 _gate_on_inferences 的 agent。"""
    with open(tc.plan_path(SID), "w", encoding="utf-8") as f:
        f.write(plan)
    a = core.DummyAgent.__new__(core.DummyAgent)
    a.turn_context = tc.TurnContext(session_id=SID)
    a._plan_gate_done = False
    a.autopilot = False
    a.current_session_id = SID
    a.history = [{"role": "system", "content": "sys"}]
    a._append_user_turn = lambda t, synthetic=None: a.history.append(
        {"role": "user", "content": t})
    # _make_confirm() 返回 confirm(prompt) -> str
    a._make_confirm = lambda: (lambda prompt: answer)
    M.set(mode, source="test")
    return a


def _run(a) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        a._gate_on_inferences()
    return buf.getvalue()


# ---------------------------------------------------------------
# 触发条件
# ---------------------------------------------------------------
def test_triggers_only_with_inferences():
    """计划里没有「推断」→ 一个字都不该输出。"""
    a = _agent(mode="a", plan=PLAN_NO_INFER)
    assert _run(a).strip() == ""
    assert a._plan_gate_done is False


def test_no_plan_no_gate(tmp_path):
    a = _agent()
    a.turn_context = tc.TurnContext(session_id="nosuch")
    assert _run(a).strip() == ""


def test_fires_once_per_turn():
    """一个会话只触发一次 —— 否则模型每改一次计划就打断一次。"""
    a = _agent(mode="a")
    _run(a)
    assert a._plan_gate_done is True
    assert _run(a).strip() == "", "第二次不该再打扰"


# ---------------------------------------------------------------
# A 模式:标注不阻塞
# ---------------------------------------------------------------
def test_mode_a_shows_inferences():
    a = _agent(mode="a")
    out = _run(a)
    assert "模板里没有教学反思栏" in out
    assert "应加独立 2 列表格" in out


def test_mode_a_does_not_block():
    """**核心**:A 模式绝不等待输入 —— 打桩函数的 answer 不该被用到。"""
    with open(tc.plan_path(SID), "w", encoding="utf-8") as f:
        f.write(PLAN_WITH_INFER)
    a = core.DummyAgent.__new__(core.DummyAgent)
    a.turn_context = tc.TurnContext(session_id=SID)
    a._plan_gate_done = False
    a.history = [{"role": "system", "content": "sys"}]
    a.current_session_id = SID

    called = []
    a._make_confirm = lambda: (lambda prompt: called.append(prompt) or "")
    M.set("a", source="test")
    _run(a)
    assert called == [], "A 模式不该调用确认输入"


def test_mode_a_does_not_touch_history():
    a = _agent(mode="a")
    before = len(a.history)
    _run(a)
    assert len(a.history) == before


# ---------------------------------------------------------------
# B 模式:标注并等待
# ---------------------------------------------------------------
def test_mode_b_waits_for_input():
    a = _agent(mode="b")
    asked = []
    a._make_confirm = lambda: (lambda p: asked.append(p) or "")
    _run(a)
    assert len(asked) == 1, "B 模式必须问一次"
    assert "推断" in asked[0]


def test_mode_b_enter_continues():
    a = _agent(mode="b", answer="")
    before = len(a.history)
    _run(a)
    assert len(a.history) == before, "回车继续,不该追加历史"


def test_mode_b_user_explanation_recorded():
    """用户给的说明要进历史 —— 否则模型下一轮看不到,白说。"""
    a = _agent(mode="b", answer="模板里本来就有「七、教学反思」")
    _run(a)
    assert len(a.history) == 2
    assert "七、教学反思" in a.history[-1]["content"]
    assert a.history[-1]["role"] == "user"


def test_mode_b_n_aborts():
    a = _agent(mode="b", answer="n")
    with pytest.raises(core.InterruptSignal):
        _run(a)


@pytest.mark.parametrize("answer", ["N", " n ", "N "])
def test_mode_b_abort_case_insensitive(answer):
    a = _agent(mode="b", answer=answer)
    with pytest.raises(core.InterruptSignal):
        _run(a)


# ---------------------------------------------------------------
# 边界:不判断内容对错
# ---------------------------------------------------------------
def test_gate_does_not_judge_content():
    """检查点只照搬模型写的推断,不评价对错。

    这是 dummy 的原则:判断权归模型。代码只做"把话摆出来"。
    """
    a = _agent(mode="a", plan="""## 推断
- 这个推断明显是错的但代码不该评价它
## 步骤
1. [判据: 命令: x] 干活
""")
    out = _run(a)
    assert "明显是错的" in out
    for word in ("不正确", "错误", "有问题", "建议", "应该改"):
        assert word not in out, f"检查点不该下判决,出现了「{word}」"
