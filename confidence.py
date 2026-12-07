"""记忆置信度算分(2026-12-07)。

============ 为什么不用模型自评 ============
原实现让抽取模型自己给 0-1 的 confidence。实测失效:

    34 条记忆里 47%(16 条)打了 ≥0.9
    而 user_said 只有 2 条(6%)

也就是说,大部分 0.9 分的事实**并不是用户说的**,和提示词要求的
"用户明确说过 → 0.9~0.95"完全脱节。

Mem0 官方文档对此的定性:
    模型自报的 confidence **不应被自动解读为校准过的正确概率**。
    可靠性高度依赖提示词怎么写,而不只是用哪个模型。

Yang et al. 2024 同样结论。所以模型给的那个数字只能当**弱先验**用。

============ 改成结构规则 ============
按**可从库里直接查到的事实**算分:

    基数(按来源,最重要的信号)
      user_said       0.90   用户亲口说的
      model_inferred  0.60   模型自己主张的
      unknown         0.50   来源不明(12-01 前的老数据),最保守

    修正
      被注入过 hits>0     ×1.05 ~ ×1.10
      时效               30 天内 ×1.0 / 30~90 天 ×0.9 / >90 天 ×0.8

    与模型自评融合
      结构分与「模型分 × 0.8」取大值 —— 模型认为重要的允许小幅上调,
      但**不能突破来源决定的上限**(model_inferred 永远 < 0.9)

    user_said 例外:模型自评不能拉低它(用户说过就是说过)

============ 这套规则的边界 ============
· 系数(0.05/0.1/0.8 等)是**初值,未校准** —— 见 design 文档 §2.5,
  必须用真实数据校准后才能说"更准"
· 能表达"来源可靠 + 近期 + 被用过",表达不了"这句话本身模糊"
· hits 有正反馈风险:用过的更容易被用,冷门的出不来
"""
from __future__ import annotations

import datetime

# ---- 基数:按来源 ----
BASE = {
    "user_said": 0.90,
    "model_inferred": 0.60,
    "unknown": 0.50,
}

# ---- 命中加成 ----
HIT_BONUS = 0.03          # hits 每多 1 次 +0.03
HIT_BONUS_CAP = 0.10      # 最多 +0.10

# ---- 时效衰减 ----
STALE_30 = 0.90
STALE_90 = 0.80

# ---- 模型自评的权重与上限 ----
MODEL_WEIGHT = 0.80
CEILING = 0.95            # 结构分上限
FLOOR = 0.30              # 结构分下限

# ============ model_inferred 的上限(2026-12-07 修正) ============
# 初版写死 0.85,想防"推断追平用户明说"。变异测试发现它**从未触发**:
#     model_inferred 最大 = 0.60(基数) + 0.10(命中封顶) = 0.70 < 0.85
# 所以那个 0.85 是死代码。
#
# 而真正的漏洞在另一头:老旧的 user_said 会衰减到
#     0.90 × 0.80(90 天+) = 0.72
# 与 model_inferred 的满分 0.70 只差 0.02 —— "用户明说"和"模型推断"
# 的区分被时效衰减抹平了,违背了 source 标注的初衷。
#
# 改成:**上限跟随来源差距**,保证 model_inferred 永远低于同龄的 user_said。
# 取 user_said 基数(0.90)与 model_inferred 基数(0.60)的中点偏下 0.70 为
# 满分情形;衰减后的 user_said(最低 0.72)仍高于它。
INFERRED_CEILING = 0.70


def _days_since(ts: str | None, now: datetime.date) -> int | None:
    """把 'YYYY-MM-DD HH:MM:SS' 之类的时间串换算成距今天数。解析不了返回 None。"""
    if not ts:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            d = datetime.datetime.strptime(str(ts)[:len(fmt) + 2].strip(), fmt).date()
            return (now - d).days
        except (ValueError, TypeError):
            continue
    return None


def structural(
    source: str | None,
    hits: int = 0,
    updated_at: str | None = None,
    today: datetime.date | None = None,
) -> float:
    """只按结构事实算分(不含模型自评)。

    这是可测试、可解释的部分 —— 给定同样的输入必然得到同样的输出。
    """
    today = today or datetime.date.today()
    score = BASE.get(str(source or "unknown"), BASE["unknown"])

    # 命中加成(封顶)
    if hits and hits > 0:
        score += min(hits * HIT_BONUS, HIT_BONUS_CAP)

    # 时效衰减
    days = _days_since(updated_at, today)
    if days is not None:
        if days > 90:
            score *= STALE_90
        elif days > 30:
            score *= STALE_30

    # 来源决定的硬上限:推断出来的东西不该和用户明说的同分
    #
    # 注:在当前参数下(基数 0.60 + 命中封顶 0.10 = 0.70 = INFERRED_CEILING)
    # 这里的 min 恰好不改变结果,是**防御性**的 —— 将来若调高 model_inferred
    # 的基数或命中加成,它才会真正起作用。保留是因为它表达的是设计意图,
    # 而且成本为零。
    if str(source or "unknown") == "model_inferred":
        score = min(score, INFERRED_CEILING)

    return round(max(FLOOR, min(CEILING, score)), 3)


def blend(
    source: str | None,
    model_conf: float | None,
    hits: int = 0,
    updated_at: str | None = None,
    today: datetime.date | None = None,
) -> float:
    """结构分 + 模型自评的融合分。注入排序用这个。

    ============ 融合规则 ============
    统一写成 max(结构分, 模型分 × MODEL_WEIGHT),再按来源封顶。

    · user_said:模型自评打八折后最多 0.80,低于结构分的 0.90,
      所以 max() 天然保住 user_said 不被拉低 —— 不需要单独分支。
    · model_inferred:结构分已在 structural() 里封到 INFERRED_CEILING,
      但 max() 可能取到模型分,所以要再封一次。

    (初版写了 user_said 单独分支和 structural 里的上限,变异测试证明
     它们删掉后行为不变 —— 属于冗余,已合并简化。)
    """
    s = structural(source, hits, updated_at, today)
    src = str(source or "unknown")

    mc = 0.0
    if model_conf is not None:
        try:
            mc = max(0.0, min(1.0, float(model_conf))) * MODEL_WEIGHT
        except (TypeError, ValueError):
            mc = 0.0

    out = max(s, mc)

    # model_inferred 的上限:模型分可能高于结构分(结构分被衰减时)
    if src == "model_inferred":
        out = min(out, INFERRED_CEILING)

    return round(max(FLOOR, min(CEILING, out)), 3)
