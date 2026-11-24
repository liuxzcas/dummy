"""
tests/test_plan_criteria.py — Phase 4 Step 1:计划与判据

锁住四件事:
1. 解析没有"## 步骤"段或没有编号行 → 返回空(等于"没写计划")
2. 前缀校验只认 命令:/量:/计数:,其余一律 none(不抛、不拦)
3. 回显只陈述事实 —— **不得出现判决性措辞**
4. 没写计划时什么都不加(不提醒不追问) —— 框架不设门槛

设计依据:docs/07-phase4-proactive/phase4-step1-plan-criteria-design.md
边界:框架只判结构,不判语义。判据内容对不对、该不该写计划,归模型。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import turn_context as tc  # noqa: E402

pytestmark = pytest.mark.fast   # 测试分组见 pytest.ini


PLAN = """## 目标
把第 20 次课课件的插图字号修好。

## 步骤
1. [判据: 量: 最小字号×显示比 >= 12pt] 改 gfx.py 的图内字号
2. [判据: 计数: 31 页全部导出成功 == 31] 重新渲染并逐页导出
3. 抽查三页看排版
4. [判据: 命令: pytest tests/ -q 退出码 0] 跑一遍测试

## 何时停下来问
字号下限是否要改。
"""


# ---------------------------------------------------------------
# 前缀校验(方案 B:只认形状,不认内容)
# ---------------------------------------------------------------
def test_three_prefixes_recognized():
    assert tc.criterion_kind("1. [判据: 命令: pytest -q] 跑测试") == "cmd"
    assert tc.criterion_kind("1. [判据: 量: 字号 >= 12pt] 改字号") == "num"
    assert tc.criterion_kind("1. [判据: 计数: 剩余 == 0] 清干净") == "count"


def test_no_prefix_is_none():
    """没写判据不是错误,只是"未声明" —— 不得抛异常、不得拦截。"""
    assert tc.criterion_kind("3. 抽查三页看排版") == "none"
    assert tc.criterion_kind("") == "none"


def test_prefix_anywhere_in_line():
    """判据写在行内任意位置都认(模型不一定会放最前面)。"""
    assert tc.criterion_kind("1. 改字号,判据: 量: >= 12pt") == "num"


def test_prefix_does_not_validate_content():
    """框架不判断据内容真伪:写 '计数: 无' 也算 count。

    这是**有意接受**的代价(设计 §3.4),真诚性由回显承担。
    """
    assert tc.criterion_kind("1. [判据: 计数: 无] 随便写") == "count"


# ---------------------------------------------------------------
# 解析
# ---------------------------------------------------------------
def test_parse_steps():
    steps = tc.parse_plan_steps(PLAN)
    assert len(steps) == 4
    assert [s["kind"] for s in steps] == ["num", "count", "none", "cmd"]
    assert "改 gfx.py" in steps[0]["text"]


def test_parse_without_section_header():
    """没有 '## 步骤' 段 → 退化成全文找编号行,仍能解析。"""
    text = "1. [判据: 命令: x] a\n2. [判据: 命令: y] b\n"
    assert len(tc.parse_plan_steps(text)) == 2


def test_parse_empty_or_garbage_returns_empty():
    """空文件/纯文字 → 空列表(调用方据此当"没写计划")。"""
    assert tc.parse_plan_steps("") == []
    assert tc.parse_plan_steps("随便写点什么，没有编号行") == []


def test_parse_malformed_never_raises():
    """畸形输入不得抛异常 —— 计划是模型写的,格式必然千奇百怪。"""
    for text in ("1.", "1、", "[判据:]", "## 步骤\n\n1. [判据: ]]", "\x00\x01"):
        tc.parse_plan_steps(text)      # 不抛即通过


# ---------------------------------------------------------------
# 计划状态与回显
# ---------------------------------------------------------------
@pytest.fixture()
def with_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    (tmp_path / tc.PLAN_FILE).write_text(PLAN, encoding="utf-8")
    return tmp_path


@pytest.fixture()
def no_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    return tmp_path


def test_plan_state_reads_file(with_plan):
    state = tc.TurnContext().plan_state()
    assert state is not None
    assert len(state["steps"]) == 4


def test_no_plan_gives_none(no_plan):
    """没写计划 → None,调用方据此什么都不做。"""
    assert tc.TurnContext().plan_state() is None
    assert tc.TurnContext().build_plan_context() is None


def test_plan_file_without_steps_gives_none(no_plan):
    """计划文件存在但没有编号行 → 仍算"没写计划"。

    这一条是上一条的加强版:文件存在时读取不会提前返回,能真正走到
    "解析不出步骤就返回 None"那段逻辑。
    (只有"文件不存在"的用例测不到它 —— 变异测试实测漏网。)
    """
    (no_plan / tc.PLAN_FILE).write_text("写了一些话，但没有编号的步骤行。",
                                        encoding="utf-8")
    assert tc.TurnContext().plan_state() is None
    assert tc.TurnContext().build_plan_context() is None


def test_plan_context_lists_each_step(with_plan):
    ctx = tc.TurnContext().build_plan_context()
    assert ctx and "[计划对照]" in ctx
    for i in range(1, 5):
        assert f"  {i}. " in ctx
    assert "未声明" in ctx                      # 第 3 步没写判据,如实标出
    assert "1 步没有声明判据" in ctx


def test_plan_context_has_no_verdict_wording(with_plan):
    """**核心护栏**:回显只陈述事实,不替模型下判断。

    verify_stop 当年就是因替模型判断被推翻(66 次调用 vs 4 次),
    这里用断言把"不许出现判决性措辞"钉死。
    """
    ctx = tc.TurnContext().build_plan_context()
    for forbidden in ("偏离", "你应该", "你必须", "你没有", "未完成", "失败"):
        assert forbidden not in ctx, forbidden


def test_plan_context_is_read_only(with_plan):
    """回显不得修改计划文件 —— 它只读。"""
    before = (with_plan / tc.PLAN_FILE).read_text(encoding="utf-8")
    tc.TurnContext().build_plan_context()
    assert (with_plan / tc.PLAN_FILE).read_text(encoding="utf-8") == before


def test_label_covers_all_kinds():
    """四种 kind 都要有标签,否则回显会 KeyError。"""
    for kind in ("cmd", "num", "count", "none"):
        assert kind in tc.CRITERION_LABEL
