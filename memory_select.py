"""记忆选择:三道闸门 + 预算作上限(2026-12-07)。

============ 为什么需要这个 ============
原注入策略:全量拉取 → confidence 降序 → 塞到 400 字符停。

三个病(2026-12-07 实测,34 条记忆):
  ① 装什么跟用户问什么**完全无关**
  ② 一条 355 字的长记忆独占 400 预算的 89%,每轮只注入 1 条(3%)
  ③ confidence 是模型自评,47% 扎堆 0.9+,排序依据不可靠

============ 改成什么 ============
Per MemCredit(arXiv:2611.15600):
    "预算应该作为上限(ceiling)而不是配额(quota)。
     选择在'没有合格候选'时停止,而不是把预算填满。"

三道闸门:
    ① 相关性  FTS 归一化分 ≥ MIN_RELEVANCE
    ② 置信度  blend 后的 confidence ≥ MIN_CONFIDENCE
    ③ 边际价值 与已选条目的词重合度 < NEAR_DUP_RATIO(去掉近似重复)

过的按 (相关性 × 置信度) 降序装填,累计超过预算就停。
**正常情况到不了预算** —— 闸门已经筛掉大部分。

============ 相关性怎么归一化 ============
FTS5 的 bm25 返回负数,越小越相关,**绝对值随查询长度和语料规模变化**,
不能直接当阈值用(实测同一库:-13.9 ~ -3.5)。

做法:**相对首名归一化**。
    最相关的那条 = 1.0
    其余 = 1 - (score - best) / DROP_RANGE   ,截断到 [0,1]

这比"批内 min-max"稳:批内 min-max 会让"这堆里最烂的"也拿 0,
而相对首名能表达"离最好的差多远"。

DROP_RANGE 取 6.0 —— 因为实测同一主题的相关条目分差在 5~10 之间,
取 6 意味着"比首名差 6 分以上就不算相关了"。这个值需要用 LoCoMo 校准。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

# ---- 闸门阈值 ----
MIN_RELEVANCE = 0.30      # 相关性下限
MIN_CONFIDENCE = 0.50     # 置信度下限
NEAR_DUP_RATIO = 0.80     # 与已选条目的词重合度 ≥ 此值视为重复
DROP_RANGE = 6.0          # bm25 相对首名差多少算"不相关"
MAX_ITEMS = 8             # 条数上限(防极端情况)

# ---- 绝对质量门槛(2026-12-07 补,同日修正) ----
# 纯相对归一化有个致命缺陷:一批候选里"最不烂的那个"总能拿到 1.0,
# 哪怕它跟问题毫无关系。实测:问"周杰伦的歌好听吗",FTS 召回的第一名
# bm25=-5.6(弱匹配),归一化后 rel=1.0 直接被注入,内容却是"用户要求
# 先给结论"—— 与周杰伦完全无关。
#
# ============ 为什么不能用固定阈值 ============
# bm25 的绝对值**随语料规模增长**:同一条"前端框架"查询实测
#     库 3 条  -> -1.28
#     库 11 条 -> -5.09
#     库 35 条 -> -8.28
# 因为 IDF = log((N-n+0.5)/(n+0.5)),N 越大,稀有词的权重越高。
#
# 固定阈值(最初拍的 -6.0)在小库上把所有记忆挡光,在大库上又形同虚设。
#
# ============ 改成随规模自适应 ============
# 用"相当于对数底数"的思路:把 bm25 除以 log(N+1) 再比。
#   score / log(N+1)  <=  -WEAK_RATIO  才算够强
#
# 标定(N=34,log=3.555,21 条真实查询人工标注"该不该命中"):
#
#     norm     判定    查询
#   -5.977   应命中   工具轮次怎么浪费的
#   -4.790   应命中   教学反思栏什么格式
#   -3.909   应命中   职业等级怎么晋升
#   -2.319   应命中   电脑为什么自己唤醒
#   -2.084   应命中   大赛什么时候在哪办      ← 最弱的相关
#   --------- 门槛应落在这两者之间 ---------
#   -1.575   应无关   周杰伦的歌好听吗        ← 最强的无关
#   -1.353   应无关   量子物理是什么
#   -1.024   应无关   帮我写个排序算法
#    0.000   应无关   今天天气怎么样
#
# 不同门槛的效果:
#     1.6 ~ 2.0  ->  相关 16/16,无关误伤 0/5   ← 最优
#     2.2        ->  相关 15/16,无关 0/5
#     2.5        ->  相关 12/16,无关 0/5       ← 初版拍的,误杀 4 条
#
# 取 1.8:两侧各留余量(相关最弱 -2.08,无关最强 -1.58)。
WEAK_RATIO = 1.8
SMALL_CORPUS = 20         # 库小于这个规模时,绝对门槛不生效

# ---- 预算(上限,不是配额) ----
BUDGET_CHARS = 400


@dataclass
class Candidate:
    """一条待选记忆。"""
    id: int
    fact: str
    category: str = ""
    source: str = "unknown"
    confidence: float = 0.5        # blend 之后的分数
    raw_score: float | None = None  # FTS bm25(原始)
    relevance: float = 0.0
    # ---- MIG-5（A1.3 OBJ-5 / A1.5 IF-2-C2/C3）----
    state: str = "inferred"        # confirmed / inferred —— 「确认」还是「推断」
    lifecycle: str = "active"      # active / historical / invalid / pending
    semantic_type: str = "fact"    # A1.3 OBJ-3 语义类型
    evidence: list[dict] = field(default_factory=list)  # 证据（A1.3 OBJ-2）

    version_id: int | None = None
    constraints: str = ""

    def line(self, label: str) -> str:
        # Selection and rendering must account for the same scoped statement.
        scope = f"（适用条件：{self.constraints}）" if self.constraints else ""
        return f"- [{label}] {self.fact}{scope}"


@dataclass
class Selection:
    """选择结果 —— 带完整理由,便于观察和测试。"""
    picked: list[Candidate] = field(default_factory=list)
    dropped: list[tuple[Candidate, str]] = field(default_factory=list)
    total_chars: int = 0

    def reason_summary(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for _, why in self.dropped:
            out[why] = out.get(why, 0) + 1
        return out


def _tokens(text: str) -> set[str]:
    """粗粒度词集合 —— 中文按 2 字滑窗,英文按单词。

    只用于判近似重复,不需要精确分词(那样会引入依赖且更慢)。
    """
    s = (text or "").lower()
    zh = set(re.findall(r"[\u4e00-\u9fff]{2}", s))
    zh |= {w for w in re.findall(r"[\u4e00-\u9fff]{3,}", s)}
    en = set(re.findall(r"[a-z0-9_]{2,}", s))
    return zh | en


def _overlap(a: set[str], b: set[str]) -> float:
    """Jaccard 之外的度量:用"较小集合被覆盖的比例"。

    为什么不用 Jaccard:一条 120 字的记忆和一条 30 字的记忆说同一件事时,
    Jaccard 会被长度差异拉低(30/120),但它们的语义重复度其实很高。
    用 min 覆盖度能抓住这种情况。
    """
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def normalise_relevance(cands: list[Candidate]) -> None:
    """把 bm25 原始分映射到 [0,1],就地写进 relevance。

    相对首名:最好的 = 1.0,差 DROP_RANGE 分以上 = 0。
    没有分数的(未命中 FTS 的候选)保持 0。
    """
    scored = [c for c in cands if c.raw_score is not None]
    if not scored:
        return
    best = min(c.raw_score for c in scored)     # bm25 越小越相关
    for c in cands:
        if c.raw_score is None:
            c.relevance = 0.0
            continue
        gap = c.raw_score - best                # ≥ 0
        c.relevance = max(0.0, 1.0 - gap / DROP_RANGE)


def select(
    cands: list[Candidate],
    budget: int = BUDGET_CHARS,
    min_relevance: float = MIN_RELEVANCE,
    min_confidence: float = MIN_CONFIDENCE,
    corpus_size: int | None = None,
    weak_ratio: float | None = None,
    max_items: int = MAX_ITEMS,
) -> Selection:
    """绝对门槛 + 三道闸门 + 预算上限,返回选中的条目与每条被丢的原因。

    corpus_size: 记忆库总条数。用于标定绝对门槛 —— bm25 的绝对值随
                 语料规模变化(见 WEAK_RATIO 注释),固定阈值必然失效。
                 不传则跳过绝对门槛。
    weak_ratio:  覆盖默认 WEAK_RATIO;传 None 且给了 corpus_size 时用默认值,
                 传 0 可显式关闭。
    """
    out = Selection()
    normalise_relevance(cands)

    # 闸门 0:绝对质量 —— 归一化只管相对排序,不管"这批整体烂不烂"
    #
    # bm25 除以 log(N+1) 消除规模影响。小库(低于 SMALL_CORPUS)时
    # 门槛天然偏松,干脆不判 —— 几条记忆本来就没有"稀有词"可言,
    # 强行判会把全部挡光。
    alive_abs: list[Candidate] = []
    gate_on = (
        corpus_size is not None
        and corpus_size >= SMALL_CORPUS
        and (weak_ratio is None or weak_ratio > 0)
    )
    ratio = WEAK_RATIO if weak_ratio is None else weak_ratio
    factor = math.log(corpus_size + 1) if gate_on else 1.0
    for c in cands:
        if gate_on and c.raw_score is not None and c.raw_score / factor > -ratio:
            out.dropped.append((c, "匹配太弱"))
        else:
            alive_abs.append(c)

    # 闸门 1+2:相对相关性 / 置信度
    alive: list[Candidate] = []
    for c in alive_abs:
        if c.lifecycle and c.lifecycle != "active":
            # MIG-5（A1.3 OBJ-5）：历史/失效/待确认 的**不**参与当前检索召回
            out.dropped.append((c, "非当前"))
            continue
        if c.relevance < min_relevance:
            out.dropped.append((c, "低相关"))
        elif c.confidence < min_confidence:
            out.dropped.append((c, "低置信"))
        else:
            alive.append(c)

    # 排序:(相关性 × 置信度) 降序 —— 两个信号都要看
    alive.sort(key=lambda c: -(c.relevance * c.confidence))

    # 闸门 3 + 预算
    chosen_tokens: list[set[str]] = []
    for c in alive:
        if len(out.picked) >= max_items:
            out.dropped.append((c, "超条数上限"))
            continue
        tk = _tokens(c.fact)
        if any(_overlap(tk, prev) >= NEAR_DUP_RATIO for prev in chosen_tokens):
            out.dropped.append((c, "近似重复"))
            continue
        # 装填:预算作上限,装不下就停(不再截断)
        need = len(c.line("x" * 12))          # 预留标签长度
        if out.total_chars + need > budget:
            out.dropped.append((c, "超预算"))
            continue
        out.picked.append(c)
        chosen_tokens.append(tk)
        out.total_chars += need

    return out
