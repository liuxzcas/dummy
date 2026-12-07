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


def _agent(mode="a", plan=PLAN_WITH_INFER):
    """造一个只够跑 _gate_on_inferences 的 agent。

    ============ 2026-12-03 改 ============
    检查点不再走 _make_confirm()(它在 autopilot 下会无条件返回 "y",
    导致 B 模式在 autopilot 里等于没生效),改成直接走输入层 read_plain。
    所以这里打的桩也跟着换成 read_plain。
    """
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


def test_mode_a_does_not_block(monkeypatch):
    """**核心**:A 模式绝不等待输入 —— 打桩函数的 answer 不该被用到。"""
    with open(tc.plan_path(SID), "w", encoding="utf-8") as f:
        f.write(PLAN_WITH_INFER)
    a = core.DummyAgent.__new__(core.DummyAgent)
    a.turn_context = tc.TurnContext(session_id=SID)
    a._plan_gate_done = False
    a.history = [{"role": "system", "content": "sys"}]
    a.current_session_id = SID

    called = []
    monkeypatch.setattr(core, "read_plain",
                        lambda prompt, src=None: (called.append(prompt), "")[1])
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
def _b(monkeypatch, answer=""):
    """B 模式 agent + read_plain 打桩。返回 (agent, 被问过的提示词列表)。"""
    a = _agent(mode="b")
    asked = []
    monkeypatch.setattr(core, "read_plain",
                        lambda prompt, src=None: (asked.append(prompt), answer)[1])
    return a, asked


def test_mode_b_waits_for_input(monkeypatch):
    a, asked = _b(monkeypatch)
    out = _run(a)
    assert len(asked) == 1, "B 模式必须等用户输入"
    # 问句走 ui.raw,补充提示走 read_plain —— 检查两个都要有
    assert "这些推断对吗" in out, out
    assert "推断" in out


def test_mode_b_enter_continues(monkeypatch):
    a, _ = _b(monkeypatch, answer="")
    before = len(a.history)
    _run(a)
    assert len(a.history) == before, "回车继续,不该追加历史"


def test_mode_b_user_explanation_recorded(monkeypatch):
    """用户给的说明要进历史 —— 否则模型下一轮看不到,白说。"""
    a, _ = _b(monkeypatch, answer="模板里本来就有「七、教学反思」")
    _run(a)
    assert len(a.history) == 2
    assert "七、教学反思" in a.history[-1]["content"]
    assert a.history[-1]["role"] == "user"


# ============ 2026-12-03: "n" 的语义改了 ============
# 原来答 n 抛 InterruptSignal。但检查点是在工具**执行完之后**调的,
# 走打断收尾会把一条正常完成的调用描述成"被打断",与用户看到的不符。
# 现在如实记一条"先别动"进历史,让模型自己判断要不要停。

def test_mode_b_n_tells_model_to_stop(monkeypatch):
    a, _ = _b(monkeypatch, answer="n")
    _run(a)
    assert "先别动" in a.history[-1]["content"], a.history[-1]
    assert a.history[-1]["role"] == "user"


@pytest.mark.parametrize("answer", ["N", " n ", "N "])
def test_mode_b_n_case_insensitive(monkeypatch, answer):
    a, _ = _b(monkeypatch, answer=answer)
    _run(a)
    assert "先别动" in a.history[-1]["content"]


def test_mode_b_n_does_not_raise(monkeypatch):
    """答 n 不该抛异常 —— 那不是打断,是正常的一轮结束。"""
    a, _ = _b(monkeypatch, answer="n")
    _run(a)          # 不抛即通过


def test_mode_b_interrupt_still_works(monkeypatch):
    """/p 打断仍然要抛 InterruptSignal(这条语义没变)。"""
    a, _ = _b(monkeypatch, answer="/p 换个做法")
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


# ---------------------------------------------------------------
# autopilot 下 B 模式仍要等人(2026-12-03 修 bug)
# ---------------------------------------------------------------
def _agent_autopilot(monkeypatch, plan=PLAN_WITH_INFER):
    """autopilot 开着的 agent + 打桩的输入层。"""
    a = _agent(mode="b", plan=plan)
    a.autopilot = True
    calls = []
    import core as _c
    monkeypatch.setattr(_c, "read_plain",
                        lambda prompt, src=None: (calls.append(prompt), "y")[1])
    return a, calls


def test_autopilot_does_not_auto_skip_gate(monkeypatch):
    """**回归锁**:autopilot 下 B 模式的检查点必须真的等输入。

    实测 bug:检查点原来复用 _make_confirm(),而它在 autopilot 下无条件
    返回 "y" —— 推断提示一闪而过,用户根本没机会答,B 模式等于没生效。

    两者的语义本来就不同:
      · 工具确认   "要不要执行这个工具" → autopilot 全批准,合理
      · 推断确认   "我这些推断对不对"   → **只有人能答**,没有自动批准
    """
    a, calls = _agent_autopilot(monkeypatch)
    _run(a)
    assert len(calls) == 1, f"autopilot 下也该等输入,实际调用 {len(calls)} 次"


def test_autopilot_tool_confirm_still_auto_approves(monkeypatch):
    """工具确认的 autopilot 语义不能被这次修改带坏。"""
    a = _agent(mode="b")
    a.autopilot = True
    assert a._make_confirm()("确认执行?") == "y"


def test_gate_autopilot_records_user_answer(monkeypatch):
    """autopilot 下用户在 B 模式给的话也要进历史。"""
    a, _ = _agent_autopilot(monkeypatch)
    import core as _c
    monkeypatch.setattr(_c, "read_plain", lambda p, src=None: "模板里本来就有")
    before = len(a.history)
    _run(a)
    assert len(a.history) > before
    assert "模板里本来就有" in a.history[-1]["content"]


def test_autopilot_gate_answer_n_tells_model_to_stop(monkeypatch):
    """用户答 n(先别动):如实告诉模型停,不伪造打断。"""
    a, _ = _agent_autopilot(monkeypatch)
    import core as _c
    monkeypatch.setattr(_c, "read_plain", lambda p, src=None: "n")
    _run(a)
    last = a.history[-1]["content"]
    assert "先别动" in last, last


# ---------------------------------------------------------------
# chat() 端到端:B 模式 /p 不崩溃,工具配对不被破坏
# ---------------------------------------------------------------
def test_mode_b_interrupt_inside_chat_does_not_crash(tmp_path, monkeypatch):
    """B 模式提示时输入 /p 应走标准打断收尾并返回 INTERRUPTED_TEXT,不能崩溃。"""
    from conftest import ScriptedLLM
    from session_store import SessionStore, INTERRUPTED_TEXT, repair_tool_pairing
    from tools import create_default_registry

    real_store = SessionStore
    monkeypatch.setattr(
        core, "SessionStore",
        lambda *a, **k: real_store(db_path=str(tmp_path / "gate_int.db")))
    monkeypatch.setattr(core, "read_plain", lambda p, src=None: "/p")
    M.set("b", source="test")

    llm = ScriptedLLM([
        ("write_file", {"path": "_plan.md", "plan": True, "content": PLAN_WITH_INFER}),
        ("terminal", {"command": "echo should_not_run"}),
    ])
    agent = core.DummyAgent(llm, create_default_registry())
    agent.autopilot = True
    out = agent.chat("开始")
    assert out == INTERRUPTED_TEXT
    assert llm.main_calls == 1, "打断后不应继续调第二轮 LLM"
    _, stats = repair_tool_pairing(agent.history)
    assert stats["total"] == 0, stats


def test_mode_b_explanation_and_budget_keep_tool_pairing_intact(tmp_path, monkeypatch):
    """B 模式说明与预算提醒都落在整批 tool 回复之后,不产生孤儿 tool 消息。"""
    from conftest import ScriptedLLM
    from session_store import SessionStore, repair_tool_pairing
    from tools import create_default_registry

    real_store = SessionStore
    monkeypatch.setattr(
        core, "SessionStore",
        lambda *a, **k: real_store(db_path=str(tmp_path / "gate_pair.db")))
    monkeypatch.setattr(core, "read_plain", lambda p, src=None: "模板里本来就有")
    M.set("b", source="test")

    llm = ScriptedLLM([
        ("write_file", {"path": "_plan.md", "plan": True, "content": PLAN_WITH_INFER}),
        ("terminal", {"command": "echo step2"}),
    ])
    agent = core.DummyAgent(llm, create_default_registry())
    agent.autopilot = True
    agent.max_tool_turns = 2
    agent.chat("开始")

    _, stats = repair_tool_pairing(agent.history)
    assert stats["total"] == 0, stats
    joined = "\n".join(str(m.get("content", "")) for m in agent.history)
    assert "模板里本来就有" in joined
    assert "[预算]" in joined
