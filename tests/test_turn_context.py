"""turn_context 测试 —— 收尾情况说明(陈述事实 + 要求自查)。

============ 这个模块的定位 ============
从"收尾验证门(判决者)"退化为"信息提供者"之后,它只做两件事:
  1. 如实列出本轮改了什么、跑了什么(事实)
  2. **要求模型对照记录自查**(2026-09-16 加,防"生成假完成结论/假依据")

第 2 点是本模块唯一带"干预"性质的部分 —— 它不判决、不驳回,
只是把「你说的」和「记录里的」摆在一起,让模型自己核对。
"""
from turn_context import TurnContext, RunRecord


import pytest  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini


def _tc(**kw):
    return TurnContext(**kw)


# ============================================================
# 基本行为:记录事实
# ============================================================
def test_empty_returns_none():
    """什么都没做 → 不打扰(返回 None)。"""
    assert _tc().build_stop_context() is None


def test_lists_changed_files():
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功: a.py")
    ctx = tc.build_stop_context()
    assert "本轮改动/新建的文件" in ctx
    assert "a.py" in ctx


def test_dedupes_repeated_changes():
    """同一个文件多次写入 → **改动列表里只列一次**。

    注:执行记录里仍会各出现一次(那是流水账,如实记录每次执行),
    去重只针对"本轮改动/新建的文件"这个汇总列表。
    """
    tc = _tc()
    for i in range(3):
        tc.note_tool_result("write_file", {"path": "a.py"}, f"写入成功 ({i})")
    ctx = tc.build_stop_context()
    changes = ctx.split("本轮执行记录")[0]        # 只取改动列表那一节
    assert changes.count("a.py") == 1, f"改动列表应去重: {changes}"


def test_lists_execution_records():
    tc = _tc()
    tc.note_tool_result("terminal", {"command": "ls -la"}, "[SHELL: git-bash] total 41 ...")
    ctx = tc.build_stop_context()
    assert "本轮执行记录" in ctx
    assert "ls -la" in ctx


def test_records_are_capped():
    """执行记录有上限,避免撑爆上下文。"""
    tc = _tc()
    for i in range(30):
        tc.note_tool_result("terminal", {"command": f"cmd{i}"}, "ok")
    ctx = tc.build_stop_context()
    assert "cmd29" in ctx          # 最近的保留
    assert "cmd0\n" not in ctx     # 最早的被丢弃


def test_reset_clears_turn():
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "ok")
    tc.reset_for_turn()
    assert tc.build_stop_context() is None


def test_disabled_returns_none():
    tc = _tc(enabled=False)
    tc.note_tool_result("write_file", {"path": "a.py"}, "ok")
    assert tc.build_stop_context() is None


# ============================================================
# 关键:要求自查(防假完成 / 假依据)
# ============================================================
def test_asks_model_to_self_check():
    """必须明确要求模型对照记录自查 —— 这是防幻觉的关键机制。

    背景:收尾验证门(硬规则)被删掉后,"任务完成了吗"完全由模型自己判断。
    风险是它会顺着语义惯性写出没做过的动作(如"测试全部通过"但根本没跑)。
    本要求是唯一的应对:把记录摆出来,要它自己核对。
    """
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功")
    ctx = tc.build_stop_context()
    assert "对照上面的记录核对" in ctx


def test_self_check_should_not_leak_into_conclusion():
    """自查是给模型自己看的，不该出现在给用户的结论里。

    ============ 两个版本的坑(都在这条测试里) ============
    09-16(conversation_20260916_203636):最后一条回复是"核对完毕…逐条对照记录",
        用户看不到任务结论 → 当时加了"一句话带过"。
    12-04(conversation_20261204_173935):"一句话带过" + "不要重复已说过的" 叠加,
        模型输出的是「核对结论:…没有夸大 / ## 结论:补验后没有需要更改的结论」——
        连带把真正的结论(前5名→技师)也省了,用户连问两次"结论是什么"。

    教训:"不要说核对过程" 和 "结论要说全" 必须分开写,只做前者会让结论一起缩水。
    """
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功")
    ctx = tc.build_stop_context()
    assert "给你自己确认用的" in ctx, "必须说清核对段不给用户看"
    assert "不要写「没有需要更改的」" in ctx, "必须禁掉自查结果冒充结论"
    assert "照样要写全" in ctx, "必须要求结论实质内容不许省"


def test_conclusion_must_stand_alone():
    """结论段要能独立看懂 —— 假设用户只读这一段。"""
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功")
    ctx = tc.build_stop_context()
    assert "能独立看懂" in ctx
    assert "假设用户只读这一段" in ctx
    assert "一条都别省" in ctx


def test_requires_separate_conclusion_section():
    """必须要求单独给"给用户看的结论"段 —— 否则它只会回应这份记录。

    这是对上面问题的正面修复:核对归核对,答复归答复,两者分开。
    """
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功")
    ctx = tc.build_stop_context()
    assert "## 结论" in ctx
    assert "独立看懂" in ctx
    assert "哪些没验证" in ctx


def test_conclusion_skips_process_but_keeps_substance():
    """禁重复的是**过程**，不是**结论**。

    ============ 两个方向都踩过(2026-09-16 / 12-04) ============
    09-16(conversation_20260916_212258):模型收尾前已写完整说明,收到"另起
        一段给结论"后又写一遍,用户看到两条几乎等价的回复。
        → 当时加了"不要重复已经说过的" + "说清了就写短一点"。

    12-04(conversation_20261204_173935):上面这条让模型把**结论本身**也省了,
        输出「## 结论:补验后没有需要更改的结论」,用户连问两次"结论是什么"。

    真正的分界:过程叙述(查了哪些资料、改了几次)该省;
    结论实质(前5名→技师这种事实)必须写全。
    """
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功")
    ctx = tc.build_stop_context()
    assert "过程不用重写" in ctx, "过程叙述该省"
    assert "查了哪些资料" in ctx, "要点明「过程」指什么"
    assert "不要只留「见上」" in ctx, "结论实质不许省"
    assert "写短一点" not in ctx, "「写短一点」这个出口会让结论一起缩水"


def test_asks_to_admit_unverified():
    """必须明确给出"没做到就说没做到"的选项。"""
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功")
    ctx = tc.build_stop_context()
    assert "没做/没验的直说" in ctx
    assert "别写成已完成" in ctx


def test_requires_claims_to_be_traceable():
    """必须要求"说过的说法要和记录对得上"。"""
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功")
    ctx = tc.build_stop_context()
    assert "核对你刚才的说法" in ctx


def test_allows_late_verification():
    """给模型一个补救出口:发现该验没验,现在补也来得及。"""
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功")
    ctx = tc.build_stop_context()
    assert "补验" in ctx


def test_does_not_issue_verdicts():
    """文案里不能出现判决措辞 —— 它是信息,不是判决。"""
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "a.py"}, "写入成功")
    ctx = tc.build_stop_context()
    for banned in ("驳回", "必须通过", "不允许收工", "判定为"):
        assert banned not in ctx, f"情况说明不该含判决措辞: {banned}"


# ============================================================
# RunRecord 渲染
# ============================================================
def test_run_record_renders_summary_and_outcome():
    r = RunRecord(tool="terminal", summary="ls -la", outcome="[SHELL] total 41")
    out = r.render()
    assert "ls -la" in out
    assert "total 41" in out


def test_long_output_is_digested():
    """超长输出要压成一行,不能把原始输出整段塞进去。"""
    tc = _tc()
    tc.note_tool_result("terminal", {"command": "big"}, "x" * 5000)
    ctx = tc.build_stop_context()
    assert len(ctx) < 2000, f"情况说明不该被单条输出撑爆(实际 {len(ctx)} 字符)"

# ============================================================
# 阶段二:批次上下文 N/M(2026-12-13)
# ============================================================
class TestBatchContext:
    """情况说明要能看出"这批共几个、这是第几个"。

    ============ 为什么要这个 ============
    方案 §8 阶段二要的形态是三种状态并列：

        [1/3] terminal: ls -la     → 已执行
        [2/3] terminal: find ...   → 被打断(可能已部分执行)
        [3/3] read_file: main.py   → 未开始

    只加字段还不够 —— note_tool_result() 只在工具**真的跑完**后调用，
    被打断和未开始的调用压根不进 runs。所以另加了 note_unexecuted()，
    并在 _backfill_pending_tool_calls / InterruptSignal 两处补记录。
    """

    def test_batch_tag_rendered(self):
        """带批次信息 → 行首出现 [i/N]。"""
        tc = _tc()
        tc.note_tool_result("terminal", {"command": "ls"}, "ok",
                            batch_index=2, batch_total=3)
        assert "[2/3]" in tc.runs[0].render()

    def test_no_batch_info_keeps_old_format(self):
        """**向后兼容**:不传批次参数时渲染与加字段之前完全一致。"""
        tc = _tc()
        tc.note_tool_result("terminal", {"command": "ls"}, "ok")
        r = tc.runs[0].render()
        assert r.startswith("- terminal: ls")
        assert "[" not in r.split("\n")[0], "没传批次却渲染出了标记"

    def test_three_states_side_by_side(self):
        """**核心断言**:已执行 / 被打断 / 未开始 三种状态都能出现在情况说明里。

        修之前只有"已执行"那一条能进 runs,模型看到 [1/3] 就断了。
        """
        tc = _tc()
        tc.note_tool_result("terminal", {"command": "ls -la"}, "总用量 0",
                            batch_index=1, batch_total=3)
        tc.note_unexecuted("terminal", "find ...",
                           batch_index=2, batch_total=3, interrupted=True)
        tc.note_unexecuted("read_file", "main.py",
                           batch_index=3, batch_total=3)

        ctx = tc.build_stop_context()
        for tag in ("[1/3]", "[2/3]", "[3/3]"):
            assert tag in ctx, f"情况说明缺 {tag}"
        assert "被打断" in ctx
        assert "未开始" in ctx

    def test_interrupted_and_skipped_are_distinguishable(self):
        """被打断 与 未开始 必须能区分 —— 两种"没执行"的原因不同。"""
        tc = _tc()
        tc.note_unexecuted("terminal", "a", batch_index=1, batch_total=2,
                           interrupted=True)
        tc.note_unexecuted("terminal", "b", batch_index=2, batch_total=2)
        first, second = tc.runs[0].outcome, tc.runs[1].outcome
        assert "被打断" in first
        assert "未开始" in second and "被打断" not in second
        assert first != second

    def test_batch_fields_default_none(self):
        """RunRecord 的批次字段默认 None —— 老代码构造实例不受影响。"""
        r = RunRecord(tool="t", summary="s", outcome="o")
        assert r.batch_index is None and r.batch_total is None
        assert "[0/0]" not in r.render()

    def test_partial_batch_info_no_tag(self):
        """只给了一半(比如只有 index 没有 total)就不渲染,避免 [2/None]。"""
        r = RunRecord(tool="t", summary="s", outcome="o", batch_index=2)
        assert "[" not in r.render().split("\n")[0]

    def test_max_runs_truncation_keeps_batch_numbers(self):
        """MAX_RUNS 截断后,留下的记录批次号仍然是原来的 —— 不重新编号。"""
        tc = _tc()
        for i in range(1, 16):
            tc.note_tool_result("terminal", {"command": f"c{i}"}, "ok",
                                batch_index=i, batch_total=15)
        assert len(tc.runs) == 12
        # 最早留下的应该是第 4 条(1-3 被挤掉了)
        assert tc.runs[0].batch_index == 4

# ============================================================
# edit_file 也要记进 changed(2026-12-15)
# ============================================================
def test_edit_file_also_recorded_in_changed():
    """**edit_file 改的文件也要进 changed** —— 2026-12-15 之前漏了。

    原来 `note_tool_result` 只在 tool_name == "write_file" 时记 path,
    edit_file 改完之后收尾对照 build_stop_context() 看不到它。
    """
    tc = _tc()
    tc.note_tool_result("edit_file", {"path": "a.py"}, "修改成功: a.py")
    ctx = tc.build_stop_context()
    assert "本轮改动/新建的文件" in ctx
    assert "a.py" in ctx


def test_edit_file_dedupes_with_write_file():
    """同一个文件 write_file 又 edit_file → 改动列表只列一次。"""
    tc = _tc()
    tc.note_tool_result("write_file", {"path": "b.py"}, "写入成功")
    tc.note_tool_result("edit_file", {"path": "b.py"}, "修改成功")
    ctx = tc.build_stop_context()
    changes = ctx.split("本轮执行记录")[0]
    assert changes.count("b.py") == 1, f"改动列表应去重: {changes}"


def test_edit_file_what_says_modified():
    """edit_file 的"做了什么"应写「修改」而不是「写入」。"""
    tc = _tc()
    tc.note_tool_result("edit_file", {"path": "c.py"}, "修改成功: c.py")
    ctx = tc.build_stop_context()
    assert "修改 c.py" in ctx

