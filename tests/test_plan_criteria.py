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
    """没有 '## 步骤' 段 → 退化成全文找编号行,仍能解析。

    实测 logs/conversation_20261125_083723.json #58:模型写的是
    「## 目标 … ## 输入事实 …」,没有"## 步骤"标题,旧实现整份丢弃。
    """
    text = "1. [判据: 命令: x] a\n2. [判据: 命令: y] b\n"
    assert len(tc.parse_plan_steps(text)) == 2


def test_real_plan_without_steps_section():
    """真实日志里的那份计划(只有目标+输入事实)—— 编号行仍要被认出来。"""
    text = """## 目标
在 D:\\ja\\linux 补齐第 15–32 次课的教案 docx。

## 输入事实
- 授课计划(19 周):每周 4 课时 = 2 次课。

## 做法
1. [判据: 命令: python mk.py 返回 0] 逐次课生成
2. [判据: 计数: 32 份全部 check_pages 通过] 全量校验
"""
    steps = tc.parse_plan_steps(text)
    assert len(steps) == 2, steps


# ---------------------------------------------------------------
# 前提段
# ---------------------------------------------------------------
def test_parse_premises():
    text = """## 目标
x

## 前提
- 奇数节次 4 课时(180 分钟)、偶数节次 2 课时(90 分钟)
- 第 5、6 周为机动,跳过不编号
- check_pages.py 只查空白页,查不出表格跨页

## 步骤
1. [判据: 命令: y] z
"""
    ps = tc.parse_plan_premises(text)
    assert len(ps) == 3
    assert "4 课时" in ps[0]
    assert not ps[0].startswith("-")      # 列表符号要去掉


def test_premises_accept_legacy_heading():
    """模型可能写「## 输入事实」(实测就是这么写的),也要认。

    2026-12-02 起这类旧格式一律按「推断」返回 —— 分不清它是读到的
    还是推出来的,就当没核实(保守方向)。
    """
    text = "## 输入事实\n- 每周 4 课时\n\n## 步骤\n1. 干活\n"
    assert tc.parse_plan_premises(text) == ["[推断] 每周 4 课时"]


def test_no_premises_returns_empty():
    assert tc.parse_plan_premises("## 步骤\n1. 干活\n") == []


def test_premise_numbers_not_taken_as_steps():
    """前提段里的编号(如「1. 每周 4 课时」)不是步骤 —— 不能混进去。"""
    text = """## 前提
1. 每周 4 课时
2. 共 19 周

## 做法
1. [判据: 命令: y] 真正的步骤
"""
    steps = tc.parse_plan_steps(text)
    assert len(steps) == 1, steps
    assert "真正的步骤" in steps[0]["text"]


# ---------------------------------------------------------------
# 完成标记(2026-11-26 实测:模型把计划当勾选清单)
# ---------------------------------------------------------------
DONE_PLAN = """## 目标
做 17 份讲稿网页

## 步骤
1. [判据: 命令: python -c "import gen_web2"] 编写生成器
2. [判据: 计数: 17 份 html 全部生成 == 17] 批量生成
3. [判据: 量: 截图无横向滚动] 目视检查

## 完成情况

1. ✅ 生成器 gen_web2.py（复用参考 html）
2. ✅ 样板第15次课：38 卡片
3. ✅ 截图目视：1400px 与 820px 都正常
"""


def test_done_section_not_counted_as_steps():
    """「## 完成情况」段里的条目不是待办步骤。

    实测(logs/conversation_20261126_110508.json #887/#890):模型在计划末尾追加
    该段后,旧的全文扫描把 5 步读成 11 步,6 条完成记录被报"未声明判据" —— 误报。
    """
    steps = tc.parse_plan_steps(DONE_PLAN)
    assert len(steps) == 3, f"应为 3 个待办步骤,实际 {len(steps)}:{steps}"
    assert all(s["kind"] != "none" for s in steps), "三个步骤都有判据,不该报未声明"


def test_done_items_parsed_separately():
    """完成记录要单独解析出来,用于回显"已完成 N 项"。"""
    done = tc.parse_plan_done(DONE_PLAN)
    assert len(done) == 3, done
    assert "gen_web2.py" in done[0]
    assert not done[0].startswith("✅"), "前导标记要去掉"


def test_done_markers_variants():
    """✅ / [x] / ✔ 都要认;普通步骤不能误判成完成。"""
    text = ("## 完成情况\n"
            "1. ✅ A 做完了\n"
            "2. [x] B 做完了\n"
            "3. ✔ C 做完了\n"
            "4. 这只是个普通条目\n")
    assert len(tc.parse_plan_done(text)) == 3
    assert len(tc.parse_plan_steps(text)) == 0


def test_done_inline_on_step_line():
    """模型也可能直接把步骤行改成 ✅ 开头(不另起段落)—— 同样不算步骤。"""
    text = """## 步骤
1. ✅ [判据: 命令: x] 这步做完了
2. [判据: 命令: y] 还没做
"""
    steps = tc.parse_plan_steps(text)
    assert len(steps) == 1, steps
    assert "还没做" in steps[0]["text"]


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
    """干净 garage + 一个会话,并把计划写进该会话的文件。"""
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    p = tmp_path / tc.plan_filename("test0001")
    p.write_text(PLAN, encoding="utf-8")
    return tmp_path


@pytest.fixture()
def no_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    return tmp_path


def test_plan_state_reads_file(with_plan):
    state = tc.TurnContext(session_id="test0001").plan_state()
    assert state is not None
    assert len(state["steps"]) == 4


def test_no_plan_gives_none(no_plan):
    """没写计划 → None,调用方据此什么都不做。"""
    assert tc.TurnContext(session_id="test0001").plan_state() is None
    assert tc.TurnContext(session_id="test0001").build_plan_context() is None


def test_plan_file_without_steps_gives_none(no_plan):
    """计划文件存在但没有编号行 → 仍算"没写计划"。

    这一条是上一条的加强版:文件存在时读取不会提前返回,能真正走到
    "解析不出步骤就返回 None"那段逻辑。
    (只有"文件不存在"的用例测不到它 —— 变异测试实测漏网。)
    """
    (no_plan / tc.plan_filename("test0001")).write_text("写了一些话，但没有编号的步骤行。",
                                        encoding="utf-8")
    assert tc.TurnContext(session_id="test0001").plan_state() is None
    assert tc.TurnContext(session_id="test0001").build_plan_context() is None


def test_plan_context_lists_each_step(with_plan):
    ctx = tc.TurnContext(session_id="test0001").build_plan_context()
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
    ctx = tc.TurnContext(session_id="test0001").build_plan_context()
    for forbidden in ("偏离", "你应该", "你必须", "你没有", "未完成", "失败"):
        assert forbidden not in ctx, forbidden


def test_plan_context_is_read_only(with_plan):
    """回显不得修改计划文件 —— 它只读。"""
    before = (with_plan / tc.plan_filename("test0001")).read_text(encoding="utf-8")
    tc.TurnContext(session_id="test0001").build_plan_context()
    assert (with_plan / tc.plan_filename("test0001")).read_text(encoding="utf-8") == before


def test_label_covers_all_kinds():
    """四种 kind 都要有标签,否则回显会 KeyError。"""
    for kind in ("cmd", "num", "count", "none"):
        assert kind in tc.CRITERION_LABEL


# ---------------------------------------------------------------
# 计划文件按会话隔离(2026-12-01 实测踩到)
# ---------------------------------------------------------------
def test_plan_file_is_per_session(monkeypatch, tmp_path):
    """不同会话用不同的计划文件 —— 这是隔离的基础。

    实测(logs/conversation_20261201_172608.json #40):12-01 的会话一个字
    没写,却回显了 11-26 那份"做 17 份 html"的计划。根因是 garage/_plan.md
    是全局单文件。
    """
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    a = tc.plan_path("aaaabbbbcccc")
    b = tc.plan_path("eeeeffff1111")
    assert a != b, "不同会话必须是不同文件"
    assert "aaaabbbb" in os.path.basename(a)
    assert "eeeebbbb" not in os.path.basename(a)


def test_other_session_plan_not_visible(monkeypatch, tmp_path):
    """**核心断言**:A 会话写的计划,B 会话读不到。"""
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    open(tc.plan_path("aaaa"), "w", encoding="utf-8").write(
        "## 步骤\n1. [判据: 命令: x] A 的活\n")

    assert tc.TurnContext(session_id="aaaa").plan_state() is not None
    assert tc.TurnContext(session_id="bbbb").plan_state() is None, \
        "B 会话不该看到 A 的计划"


def test_same_session_reloads_own_plan(monkeypatch, tmp_path):
    """同一会话(resume)仍读得到自己的计划。"""
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    open(tc.plan_path("same1234"), "w", encoding="utf-8").write(
        "## 步骤\n1. [判据: 命令: x] 自己的活\n")
    st = tc.TurnContext(session_id="same1234").plan_state()
    assert st and len(st["steps"]) == 1


def test_no_session_falls_back_to_legacy(monkeypatch, tmp_path):
    """没有 session_id 时退回旧共享文件名(兼容早期调用路径)。"""
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    assert os.path.basename(tc.plan_path(None)) == tc.PLAN_FILE_LEGACY


def test_context_shows_actual_filename(monkeypatch, tmp_path):
    """回显里要写真实文件名 —— 否则模型看到 _plan.md 却找不到。"""
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    open(tc.plan_path("f00d1234"), "w", encoding="utf-8").write(
        "## 步骤\n1. [判据: 命令: x] 干活\n")
    ctx = tc.TurnContext(session_id="f00d1234").build_plan_context()
    assert ctx and "_plan_f00d1234.md" in ctx, ctx[:200]


# ---------------------------------------------------------------
# 读到的 / 推断 分家(2026-12-02)
# ---------------------------------------------------------------
SPLIT_PLAN = """## 目标
给教案加教学反思栏

## 读到的
- 模板有 4 个表（来源：tpl_struct.txt）
- 教学环节表 2 行 x 2 列

## 推断
- 模板里没有教学反思栏（只看了前几段）
- 应加独立 2 列表格

## 步骤
1. [判据: 命令: v.py 退出码 0] 改生成器
"""


def _write(monkeypatch, tmp_path, text, sid="test0001"):
    monkeypatch.setattr(tc.workspace, "ensure", lambda: str(tmp_path))
    open(tc.plan_path(sid), "w", encoding="utf-8").write(text)
    return sid


def test_read_and_infer_are_separated(monkeypatch, tmp_path):
    """**核心**:「读到的」和「推断」必须能区分开返回。

    事故现场:模型把"模板里没有这一栏"(只看了前几段)当成事实写进计划,
    再基于它做改造。分开之后回显能把推断单独摆出来。
    """
    prem = tc.parse_plan_premises(SPLIT_PLAN)
    read = [p for p in prem if p.startswith("[读到]")]
    infer = [p for p in prem if p.startswith("[推断]")]
    assert len(read) == 2, prem
    assert len(infer) == 2, prem
    assert "模板有 4 个表" in read[0]
    assert "没有教学反思栏" in infer[0]


def test_parse_inferences_only_returns_inferred(monkeypatch, tmp_path):
    inf = tc.parse_plan_inferences(SPLIT_PLAN)
    assert len(inf) == 2
    assert all("读到的" not in x for x in inf)
    assert any("没有教学反思栏" in x for x in inf)


def test_legacy_premise_counts_as_inferred(monkeypatch, tmp_path):
    """旧「## 前提」段:分不清读到还是推断 → 一律按推断(保守,没核实)。"""
    legacy = "## 前提\n- 每周 4 课时\n## 步骤\n1. [判据: 命令: x] 干活\n"
    prem = tc.parse_plan_premises(legacy)
    assert prem == ["[推断] 每周 4 课时"], prem
    assert tc.parse_plan_inferences(legacy) == ["每周 4 课时"]


def test_context_highlights_inferences(monkeypatch, tmp_path):
    """回显里「推断」要单独成段并带警示 —— 这是给人看的机会。"""
    sid = _write(monkeypatch, tmp_path, SPLIT_PLAN)
    ctx = tc.TurnContext(session_id=sid).build_plan_context()
    assert "读到的" in ctx, ctx
    assert "推断" in ctx
    assert "没核实" in ctx, "要明确标出推断没经过核实"
    assert "没有教学反思栏" in ctx
    # 顺序:读到的在前,推断在后
    assert ctx.index("读到的") < ctx.index("推断(")


def test_numbers_in_premise_sections_not_counted_as_steps(monkeypatch, tmp_path):
    """读到/推断段里的编号不能被当成步骤。"""
    plan = ("## 读到的\n1. 表0 有 4 行\n2. 表1 有 9 行\n"
            "## 推断\n1. 应该拆成两页\n"
            "## 步骤\n1. [判据: 命令: x] 真步骤\n")
    assert len(tc.parse_plan_steps(plan)) == 1, tc.parse_plan_steps(plan)


def test_unchanged_previous_plan_is_not_a_current_instruction(with_plan):
    ctx = tc.TurnContext(session_id="test0001")
    assert ctx.build_plan_context()
    ctx.reset_for_turn()
    assert ctx.plan_state() is None and ctx.build_plan_context() is None
    with open(tc.plan_path(ctx.session_id), "a", encoding="utf8") as f:
        f.write("\n新证据推翻了原基线\n")
    assert ctx.build_plan_context()


def test_branch_evidence_survives_long_turn_only(with_plan):
    ctx = tc.TurnContext(session_id="test0001")
    ctx.note_tool_result("terminal", {"command": "git log -1 origin/main && git branch --show-current"},
                         "32ce748\nfeat/memory-subsystem-design")
    for i in range(20):
        ctx.note_tool_result("terminal", {"command": f"echo {i}"}, str(i))
    rendered = ctx.build_plan_context()
    assert "32ce748" in rendered and "feat/memory-subsystem-design" in rendered
    ctx.reset_for_turn()
    assert not ctx.build_plan_context()
