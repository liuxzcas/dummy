"""
tests/test_memory_select.py — 记忆选择:绝对门槛 + 三道闸门 + 预算作上限

============ 为什么 ============
原注入:全量拉取 → confidence 降序 → 塞到 400 字符停。三个病(34 条实测):
  ① 装什么跟用户问什么完全无关
  ② 一条 355 字独占预算 89%,每轮只注入 1 条
  ③ confidence 模型自评不可靠

改成 Per MemCredit(arXiv:2611.15600):预算作上限(ceiling)而非配额(quota)。

本文件锁住:
1. 绝对门槛 —— 弱匹配不管排第几都丢(实测踩过的坑)
2. 相对门槛 —— 比首名差太多的丢
3. 置信度门槛
4. 近似重复去掉
5. 预算作上限:装不下就跳过,不截断、不硬塞
6. 每条丢弃都有可读原因
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import memory_select as M  # noqa: E402

pytestmark = pytest.mark.core


def C(i, fact, conf=0.9, raw=None, src="user_said", cat="项目"):
    return M.Candidate(id=i, fact=fact, category=cat,
                       source=src, confidence=conf, raw_score=raw)


# ---------------------------------------------------------------- 绝对门槛
def test_weak_best_match_is_dropped():
    """**核心断言**:一批里最好的那个也可能是垃圾。

    实测:问"周杰伦的歌好听吗",FTS 首名 bm25=-5.6(弱匹配),
    纯相对归一化后 rel=1.0 被注入,内容却是"用户要求先给结论"。
    """
    # corpus_size=34:-5.6/log(35) = -1.58 > -1.8 → 弱,丢弃
    sel = M.select([C(1, "用户要求先给结论", raw=-5.6)], corpus_size=34)
    assert not sel.picked, "弱匹配必须被绝对门槛挡掉"
    assert ("匹配太弱" in sel.reason_summary())


def test_strong_match_passes_absolute_gate():
    """强匹配(-13 级)要通过。"""
    sel = M.select([C(1, "河南省职业技能等级晋升规则", raw=-13.9)], corpus_size=34)
    assert sel.picked, "强匹配不该被挡"


def test_absolute_gate_independent_of_ranking():
    """绝对门槛看原始分,不看排第几。"""
    cands = [
        C(1, "强匹配", raw=-14.0),
        C(2, "弱匹配", raw=-5.0),
        C(3, "更弱", raw=-1.0),
    ]
    sel = M.select(cands, corpus_size=34)
    picked_ids = {c.id for c in sel.picked}
    assert 1 in picked_ids
    assert 2 not in picked_ids and 3 not in picked_ids


# ---------------------------------------------------------------- 相对门槛
def test_far_from_best_is_dropped():
    """比首名差 DROP_RANGE 分以上的,相对相关性归零(即使绝对值不弱)。"""
    cands = [
        C(1, "很相关的内容甲", raw=-20.0),
        C(2, "差很多的乙丙丁", raw=-13.0),   # 差 7 分 > DROP_RANGE=6
    ]
    # 不传 corpus_size = 关掉绝对门槛,只测相对门槛
    sel = M.select(cands)
    picked_ids = {c.id for c in sel.picked}
    assert 1 in picked_ids
    assert 2 not in picked_ids


def test_normalise_relevance_maps_best_to_one():
    """最相关的归一化到 1.0。"""
    cands = [C(1, "a", raw=-10.0), C(2, "b", raw=-8.0)]
    M.normalise_relevance(cands)
    assert cands[0].relevance == 1.0
    assert 0.0 < cands[1].relevance < 1.0


def test_normalise_without_scores():
    """没有任何分数时全部归零,不崩。"""
    cands = [C(1, "a", raw=None)]
    M.normalise_relevance(cands)
    assert cands[0].relevance == 0.0


# ---------------------------------------------------------------- 置信度门槛
def test_low_confidence_dropped():
    sel = M.select([C(1, "相关内容", conf=0.2, raw=-14.0)])
    assert not sel.picked
    assert "低置信" in sel.reason_summary()


def test_confidence_affects_ranking():
    """相关性相近时,置信度高的排前面。"""
    cands = [
        C(1, "内容甲", conf=0.55, raw=-12.0),
        C(2, "内容乙", conf=0.90, raw=-12.0),
    ]
    sel = M.select(cands)
    assert sel.picked[0].id == 2


# ---------------------------------------------------------------- 近似重复
def test_near_duplicate_dropped():
    """两条说同一件事的,只留一条。"""
    a = "河南省技能大赛赛项前五名可以晋升技师等级"
    b = "河南省技能大赛赛项前五名可以晋升技师等级制度"
    sel = M.select([C(1, a, raw=-15.0), C(2, b, raw=-14.0)])
    assert len(sel.picked) == 1
    assert "近似重复" in sel.reason_summary()


def test_different_facts_both_kept():
    """不同的事都要留下。"""
    sel = M.select([
        C(1, "赛项前五名可以晋升技师等级", raw=-15.0),
        C(2, "教学反思栏应放在教学环节表末尾", raw=-14.0),
    ])
    assert len(sel.picked) == 2


# ---------------------------------------------------------------- 预算作上限
def test_budget_is_ceiling_not_quota():
    """候选少时不会硬凑 —— 只有 1 条就只注入 1 条。"""
    sel = M.select([C(1, "短事实", raw=-15.0)], budget=400)
    assert len(sel.picked) == 1
    assert sel.total_chars < 400


def test_over_budget_item_skipped_not_truncated():
    """**预算作上限**:装不下的整条跳过,不截断。"""
    long_fact = "长" * 500
    sel = M.select([C(1, long_fact, raw=-15.0)], budget=100)
    assert not sel.picked, "装不下应该整条丢掉,而不是截断塞进去"
    assert "超预算" in sel.reason_summary()


def test_short_item_fills_after_long_one_skipped():
    """长的装不下,不该挡住后面短的。"""
    sel = M.select([
        C(1, "长" * 500, raw=-15.0),
        C(2, "短", raw=-14.0),
    ], budget=100)
    ids = {c.id for c in sel.picked}
    assert 2 in ids, "长的装不下时,短的应该顶上来"


def test_max_items_respected():
    """条数上限生效。"""
    cands = [C(i, f"事实内容{i}号", raw=-15.0 - i * 0.1) for i in range(20)]
    sel = M.select(cands, max_items=3, budget=99999)
    assert len(sel.picked) <= 3


# ---------------------------------------------------------------- 可观测
def test_every_drop_has_reason():
    """每条被丢的都有可读原因 —— 便于线上观察闸门是否过严。"""
    cands = [
        C(1, "弱", raw=-1.0),
        C(2, "低置信", conf=0.1, raw=-15.0),
        C(3, "强", raw=-16.0),
    ]
    sel = M.select(cands)
    assert len(sel.picked) + len(sel.dropped) == len(cands)
    for _, why in sel.dropped:
        assert why, "丢弃原因不能为空"


def test_empty_input():
    sel = M.select([])
    assert not sel.picked and not sel.dropped


# ---------------------------------------------------------------- 真实场景回归
def test_irrelevant_question_injects_nothing():
    """问一个库里没有的主题 → 一条都不注入。

    这是修好之前最关键的行为:旧实现会照样注入置信度最高的那条。
    """
    cands = [C(1, "用户要求回答先给结论", conf=0.9, raw=-5.6)]
    sel = M.select(cands, corpus_size=34)
    assert not sel.picked


# ---------------------------------------------------------------- 规模自适应
def test_small_corpus_gate_disabled():
    """小库(几条记忆)不做绝对门槛 —— 否则全被挡光。

    实测:2 条记忆时,同一条查询的 bm25 只有 -0.0 到 -1.28,
    任何固定阈值都会误杀。
    """
    sel = M.select([C(1, "前端框架用 Vue", raw=-1.28)], corpus_size=3)
    assert sel.picked, "小库不该被绝对门槛挡光"


def test_bm25_absolute_value_grows_with_corpus():
    """记录 bm25 随库增长的实测事实 —— 这是不能用固定阈值的根据。

    同一条"前端框架"查询:
        库 3 条   -> -1.28
        库 11 条  -> -5.09
        库 35 条  -> -8.28
    """
    # 这个测试锁定"缩放"这个设计决定,而不是具体数值
    import math
    assert math.log(35) > math.log(11) > math.log(3)
    # 同样 -5.6 的分数,在不同库规模下判定应该不同
    weak_big = M.select([C(1, "弱", raw=-5.6)], corpus_size=34)
    weak_small = M.select([C(1, "弱", raw=-5.6)], corpus_size=3)
    assert not weak_big.picked, "大库里 -5.6 算弱"
    assert weak_small.picked, "小库里同一个分数不算弱"


# ---------------------------------------------------------------- 门槛标定回归
@pytest.mark.parametrize("raw,should_pass,why", [
    (-13.9, True,  "职业等级怎么晋升的首名(强匹配)"),
    (-8.24, True,  "电脑为什么自己唤醒的首名"),
    (-5.60, False, "周杰伦那次的弱匹配"),
    (-3.93, False, "更弱的字面擦边"),
])
def test_calibrated_threshold(raw, should_pass, why):
    """门槛 1.8 的标定回归(N=34,log(35)=3.555)。

    实测 21 条真实查询的分界:
        相关最弱 -2.084(大赛什么时候在哪办)
        无关最强 -1.575(周杰伦的歌好听吗)
    """
    sel = M.select([C(1, "测试内容" * 5, raw=raw)], corpus_size=34)
    assert bool(sel.picked) == should_pass, why
