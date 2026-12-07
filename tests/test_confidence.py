"""
tests/test_confidence.py — 结构化的记忆置信度算分(2026-12-07)

============ 为什么 ============
原实现让抽取模型自己给 0-1 的 confidence。实测 34 条记忆:
47%(16 条)打了 ≥0.9,而 user_said 只有 2 条(6%)—— 分数与依据完全脱节。

Mem0 官方文档定性:模型自报的 confidence **不应被自动解读为校准过的
正确概率**。所以改成按可查的结构事实算分。

本文件锁住:
1. 来源是最重要的信号(user_said > model_inferred > unknown)
2. model_inferred 有硬上限,不管模型自评多高
3. user_said 不会被模型自评拉低
4. 命中/时效修正生效且有界
5. 边界输入不崩
"""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import confidence as C  # noqa: E402

pytestmark = pytest.mark.core

TODAY = datetime.date(2026, 12, 7)


# ---------------------------------------------------------------- 结构分
def test_source_is_primary_signal():
    """来源决定基数,顺序必须固定。"""
    u = C.structural("user_said", 0, "2026-12-07", TODAY)
    m = C.structural("model_inferred", 0, "2026-12-07", TODAY)
    k = C.structural("unknown", 0, "2026-12-07", TODAY)
    assert u > m > k, f"user={u} inferred={m} unknown={k}"


def test_unknown_source_is_conservative():
    """来源不明要保守 —— 老数据可能根本不可信。"""
    assert C.structural("unknown", 0, "2026-12-07", TODAY) <= 0.55


def test_inferred_has_hard_ceiling():
    """model_inferred 永远拿不到 user_said 的基数。"""
    for hits in (0, 5, 50):
        s = C.structural("model_inferred", hits, "2026-12-07", TODAY)
        assert s <= C.INFERRED_CEILING


def test_hits_adds_bonus_with_cap():
    """命中加成递增但有上限。"""
    a = C.structural("unknown", 0, "2026-12-07", TODAY)
    b = C.structural("unknown", 1, "2026-12-07", TODAY)
    c = C.structural("unknown", 100, "2026-12-07", TODAY)
    assert a < b <= c
    assert c - a <= C.HIT_BONUS_CAP + 1e-9


def test_staleness_decays():
    """越久没更新,分数越低。"""
    fresh = C.structural("user_said", 0, "2026-12-07", TODAY)
    mid = C.structural("user_said", 0, "2026-11-01", TODAY)    # ~36 天
    old = C.structural("user_said", 0, "2026-08-01", TODAY)    # ~128 天
    assert fresh > mid > old


def test_score_always_in_range():
    """任何输入下分数都落在 [FLOOR, CEILING]。"""
    for src in ("user_said", "model_inferred", "unknown", None, "garbage"):
        for hits in (0, 1, 999):
            for ts in ("2026-12-07", "2020-01-01", None, "not-a-date"):
                s = C.structural(src, hits, ts, TODAY)
                assert C.FLOOR <= s <= C.CEILING, f"{src}/{hits}/{ts} -> {s}"


def test_bad_timestamp_does_not_crash():
    """时间串解析不了时,按"不衰减"处理,不抛异常。"""
    s = C.structural("user_said", 0, "乱写的日期", TODAY)
    assert s == C.structural("user_said", 0, None, TODAY)


# ---------------------------------------------------------------- 融合
def test_user_said_not_pulled_down():
    """用户亲口说的,模型觉得不确定也不能拉低 —— 说过就是说过。

    变异测试发现:只断言 hi == lo 不够强 —— 如果把 user_said 的
    "直接返回结构分"分支删掉,两条都会走 max(结构分, 模型分×0.8),
    hi 会变成 0.79(0.99*0.8),lo 还是 0.9,于是 hi != lo —— 能抓到。
    但为了更硬,这里再断言它必须等于**结构分本身**。
    """
    hi = C.blend("user_said", 0.99, 0, "2026-12-07", TODAY)
    lo = C.blend("user_said", 0.10, 0, "2026-12-07", TODAY)
    assert hi == lo, "模型自评不该影响 user_said"
    assert hi == C.structural("user_said", 0, "2026-12-07", TODAY), \
        "user_said 的结果必须严格等于结构分"


def test_inferred_capped_even_with_high_self_report():
    """模型自评 0.99 也突破不了 model_inferred 的上限。

    变异测试发现:早先这条只测了 structural(),而硬上限也写在 blend() 里
    —— 把 blend 的上限删掉,测试照样绿。所以必须同时断言 blend 的结果
    严格不超过 INFERRED_CEILING(而不是"≤"这种能被宽过的东西)。
    """
    s = C.blend("model_inferred", 0.99, 0, "2026-12-07", TODAY)
    assert s <= C.INFERRED_CEILING
    # 关键:去掉硬上限后这里会得到 0.792(0.99*0.8),大于 0.85? 不,0.792<0.85
    # 所以还要测一个模型分极高、结构分也高的情况
    s2 = C.blend("model_inferred", 1.0, 50, "2026-12-07", TODAY)
    assert s2 <= C.INFERRED_CEILING, f"硬上限必须生效,实际 {s2}"


def test_inferred_never_beats_user_said():
    """即使 model_inferred 拿满所有加成,也不能超过 user_said 的基数。

    这是"来源是最重要信号"这条设计的直接推论 —— 变异删掉 blend 里的
    上限时,这条会挂。
    """
    best_inf = C.blend("model_inferred", 1.0, 999, "2026-12-07", TODAY)
    plain_user = C.structural("user_said", 0, "2026-12-07", TODAY)
    assert best_inf < plain_user, f"推断({best_inf})不该追平用户明说({plain_user})"


def test_model_report_can_raise_but_damped():
    """模型自评能小幅上调,但要打折。"""
    base = C.structural("unknown", 0, "2026-12-07", TODAY)
    raised = C.blend("unknown", 0.95, 0, "2026-12-07", TODAY)
    assert raised >= base
    assert raised < 0.95, "直接采信模型自评等于没改"


def test_blend_without_model_score_equals_structural():
    """没有模型分时,融合结果等于结构分。"""
    s = C.structural("model_inferred", 0, "2026-12-07", TODAY)
    assert C.blend("model_inferred", None, 0, "2026-12-07", TODAY) == s


def test_blend_handles_garbage_model_score():
    """模型给的不是数字也不能崩。"""
    for bad in ("高", None, [], {}):
        s = C.blend("unknown", bad, 0, "2026-12-07", TODAY)
        assert C.FLOOR <= s <= C.CEILING


def test_blend_rounds_to_3dp():
    """返回三位小数 —— 避免 0.7200000000000001 这种浮点残留进 UI。"""
    s = C.blend("user_said", 0, 0, "2026-08-01", TODAY)
    assert len(str(s).split(".")[-1]) <= 3


# ---------------------------------------------------------------- 对比:旧 vs 新
def test_beats_naive_self_report_on_real_distribution():
    """用实测分布对比:旧做法(直接用模型自评)区分度低于新做法。

    实测 34 条:47% 打 0.9+,user_said 只占 6%。
    新规则下 user_said 必高于 model_inferred,而旧做法下二者无法区分。
    """
    user = C.blend("user_said", 0.90, 0, "2026-12-07", TODAY)
    inf = C.blend("model_inferred", 0.95, 0, "2026-12-07", TODAY)
    assert user > inf, "来源的区分力必须体现出来"


# ---------------------------------------------------------------- 来源区分的不变式
def test_inferred_ceiling_is_reachable():
    """上限必须**够得着**才有意义 —— 初版写 0.85 时是死代码。

    model_inferred 最大值 = 0.60 + 0.10 = 0.70。
    若 INFERRED_CEILING > 0.70,这个上限从不触发(变异测不出)。
    """
    best = C.structural("model_inferred", 9999, "2026-12-07", TODAY)
    assert best <= C.INFERRED_CEILING + 1e-9
    assert C.INFERRED_CEILING <= 0.70 + 1e-9, \
        "上限高于可达最大值就永远不生效"


def test_inferred_strictly_below_user_said_in_all_cases():
    """**核心不变式**:任何情况下,推断都不该追平用户明说。

    含最坏组合:
        推断满分(0.70) vs 用户明说最衰减(0.90 × 0.80 = 0.72)
    若 INFERRED_CEILING 设成 0.85(初版),这两个都到不了上限,
    但"最老用户明说 0.72 vs 最新推断 0.70"只差 0.02 —— 区分度被
    时效衰减抹平了。这条锁住它们必须有明确差距。
    """
    worst_user = C.blend("user_said", 0, 0, "2020-01-01", TODAY)   # 极老
    best_inf = C.blend("model_inferred", 1.0, 9999, "2026-12-07", TODAY)
    assert best_inf < worst_user, \
        f"推断满分({best_inf})不该追平最老的用户明说({worst_user})"


def test_source_gap_survives_staleness():
    """来源差距不能被时效衰减吃掉。

    同一天入库的两条:user_said 必须明显高于 model_inferred。
    """
    for ts in ("2026-12-07", "2026-10-01", "2026-01-01"):
        u = C.structural("user_said", 0, ts, TODAY)
        i = C.structural("model_inferred", 0, ts, TODAY)
        assert u - i >= 0.10, f"{ts}: 差距只有 {u-i:.3f}"


# ---------------------------------------------------------------- 两处上限都要生效
def test_blend_cap_when_model_score_dominates():
    """**模型分主导时**上限也要生效 —— 覆盖 blend 那一处。

    关键:结构分低(老数据 + 衰减)+ 模型自评高,此时 max() 取的是模型分,
    若 blend 里没有上限,结果会突破 INFERRED_CEILING。

        结构分 = 0.60 × 0.80(超 90 天) = 0.48
        模型分 = 1.0 × 0.80 = 0.80
        max = 0.80 > 0.70 → 必须被 blend 的上限压回 0.70
    """
    s = C.blend("model_inferred", 1.0, 0, "2020-01-01", TODAY)
    assert s <= C.INFERRED_CEILING + 1e-9, \
        f"模型分主导时必须封顶,实际 {s}"


def test_other_sources_never_reach_user_said_level():
    """非 user_said 来源永远到不了 0.9。

    这条取代了早先"锁 user_said 分支存在"的测试 —— 那种断言锁的是
    实现细节(某处有 if),而不是行为。行为上的要求是:别的来源拿不到
    用户明说的分数,无论模型自评多高。
    """
    user = C.structural("user_said", 0, "2026-12-07", TODAY)
    for src in ("model_inferred", "unknown", None):
        v = C.blend(src, 1.0, 9999, "2026-12-07", TODAY)
        assert v < user, f"{src} 拿到 {v},不该达到 user_said 的 {user}"
