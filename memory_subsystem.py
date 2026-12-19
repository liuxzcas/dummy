"""memory_subsystem.py — Memory Subsystem 的门面（MIG-4.5，2026-12-17）

============ 这是什么 ============
Memory Subsystem 的**门面（Facade）**——它把「记忆」这一整套对外收成 2~4 个方法：

  retrieve(query)      → 读（A1.5 IF-2）：召回 + 选择 + 历史兜底 → 结构化结果
  ingest(history, sid) → 写（A1.5 IF-1）：把一段对话抽成 记忆+Event+Evidence

============ 为什么要它 ============
之前「编排」长在 `core.DummyAgent` 里：
  - `core.recall_memories` 直接读 self.session_store / self.history
  - `core._retrieve_history_evidence` 直接读 self.current_session_id / len(self.history)
  → Memory 依赖了 core 的实现细节（history[0] 文本、len(self.history)）。

解耦方案（`A5.3-解耦方案_V0.1.md`）：
  - 要解的是「Memory 依赖 core 的实现细节」；Memory 与 Runtime 的联系（IF-1..4）是必要的
  - 本模块 = 「Memory 提供」那半：只读、只算、只回**结构化**数据
  - 怎么拼成 history[0] 文本、排第几、要不要注入 → 归 core 的适配层（Context Assembler）

============ 边界（硬约束）============
  - **不 import core**（也不 import ui）—— [守卫 tests/test_memory_decoupling.py]
  - **不碰 self.history / history[0] / _inject_section**
    （「本轮已发到哪条」作为参数传进来 —— 见 MemoryQuery.exclude_*）
  - 返回的是结构化对象（Selection / 片段 / 条数），**不是** prompt 文本

============ SDD ============
  A1.5-IF2-1  返回中每条记忆都带证据（不是裸文本）   [MIG-5 做]
  A1.5-IF2-4  调用方可限制返回规模               → MemoryQuery.budget
  A1.5-IF2-5  「Memory 负责提供记忆，Assembler 决定怎么用」→ 本模块只提供
  A1.5-IF2-6  换掉 Assembler 实现不影响 Memory      → 无 core 依赖
  A1.5-IF1-1  提交一条信息后能得到明确回应（已受理/已拒绝/待处理）
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import confidence as confidence_mod
import memory_select

# 默认预算 / 召回上限 —— 与 core 侧原先的常量数值对齐（400 / 10）。
# 放这里是因为「返回受预算控制」是 IF-2 的约束（A1.5-IF2-4 / IF-2-C5）：
# 调用方可传不同值（MemoryQuery.budget / recall_limit）。
DEFAULT_BUDGET = 400
DEFAULT_RECALL_LIMIT = 10
HISTORY_SNIPPET_BUDGET = 200


@dataclass
class MemoryQuery:
    """一次检索请求（A1.5 IF-2 的入参）。

    exclude_session_id / exclude_max_seq：「这一段历史已经在（调用方的）上下文里了，
    不要再返回」—— 由**调用方**告诉 Memory（而不是 Memory 去读调用方的 history）。
    save_history 用 enumerate(history, start=1) 定 seq → seq <= max_seq 即「已在」。

    SDD: A1.6-TC-N7 ④（不重复返回已提供的内容）
    """
    query: str
    exclude_session_id: str | None = None
    exclude_max_seq: int = 0
    budget: int = DEFAULT_BUDGET
    recall_limit: int = DEFAULT_RECALL_LIMIT
    history_budget: int = HISTORY_SNIPPET_BUDGET
    include_history: bool = True


def _query_anchors(query: str) -> set[str]:
    """保留编号、分支名称和中文问句中的英文标识，普通英文问句仍可扩展同义词。"""
    query = query.lower()
    ids = set(re.findall(r"pr\s*#\d+|[a-z0-9]+(?:[-_][a-z0-9]+)+", query))
    if re.search(r"[一-鿿]", query):
        ids.update(re.findall(r"[a-z][a-z0-9_-]{3,}", query))
    return ids - {"https", "http", "github", "compare", "branch", "version"}


def _related_history(query: str, snippet: str, anchors: set[str]) -> bool:
    if anchors:
        return any(re.search(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])",
                             snippet.lower()) for a in anchors)
    if not re.search(r"对比|比较|比对", query):
        return True
    # 纯中文比较请求：只有泛化词重合时，宁可不注入其他任务。
    generic = r"全面|对比|比较|比对|一下|项目|版本|最新|区别|差异|内容|这个|这一|那个|两个"
    words = re.split(generic, query)
    return any(part[i:i + 2] in snippet for word in words
               for part in re.findall(r"[一-鿿]+", word) for i in range(len(part) - 1))


class MemorySubsystem:
    """Memory Subsystem 的门面。

    依赖：session_store（SQLite） + memory_extractor（LLM 抽取）——
    都是**构造注入**。不认识 core，不认识 history。
    """

    def __init__(self, store=None, memory_extractor=None):
        # store / extractor 是**默认值**：调用方可每次传（core 的 session_store 可能被
        # 替换，例如测试 make_agent 里 agent.session_store = store）——
        # 所以 retrieve()/ingest() 都接受显式传参，优先于 self.store。
        self.store = store
        self.memory_extractor = memory_extractor

    # ------------------------------------------------------------------
    # 读：IF-2
    # ------------------------------------------------------------------
    def retrieve(self, q: MemoryQuery, store=None, memory_extractor=None) -> dict[str, Any]:
        """召回 + 选择 + 历史兜底 → 结构化结果（**不**拼 prompt 文本、不注入）。

        返回 dict：
          sel        memory_select.Selection（picked / dropped / total_chars）
          hist_lines list[str]   历史兜底片段（messages 源）
          mems_count int         记忆库总条数
          hist_omitted int       因「已在上下文里」被排除的命中数（可选，给可见性用）

        SDD: A1.5-IF2-5, A1.5-IF2-6, A1.6-TC-N7 ④
        """
        store = store if store is not None else self.store
        sel = memory_select.Selection()
        hist_lines: list[str] = []
        mems = store.list_memories()
        mems_count = len(mems)
        # ============ MIG-5.4（2026-12-18）：空库**不**跳过历史兜底 ============
        # 旧实现：if not mems: return（连 _history_evidence 都不跑）。
        # 恰恰在「抽取器一条都没抽到」的时候，历史兜底最有价值。
        # 所以：空库 → 跳过 memories 召回（没有可召回的），但**仍走 history_evidence**。
        if not mems:
            hist_lines, omitted = self._history_evidence(
                q, store=store, memory_extractor=memory_extractor)
            return {"sel": sel, "hist_lines": hist_lines, "mems_count": 0,
                    "hist_omitted": omitted}
        by_id = {m["id"]: m for m in mems}

        # ---------- ① 召回（memories 源） ----------
        cands: list[memory_select.Candidate] = []
        try:
            for hit in store.search(q.query, source="memory",
                                         limit=q.recall_limit):
                m = by_id.get(hit.get("seq"))
                if m is None:
                    continue
                # MIG-5（A1.5 IF-2-C2/C3）：带状态 + 带证据
                try:
                    vid = m.get("version_id")
                    ev = store.list_evidence(m["id"], version_id=vid) if vid is not None else []
                except Exception:
                    ev = []
                cands.append(memory_select.Candidate(
                    id=m["id"],
                    fact=m["fact"],
                    category=m.get("category") or "",
                    source=m.get("source") or "unknown",
                    confidence=confidence_mod.blend(
                        m.get("source"), m.get("confidence"),
                        m.get("hits") or 0, m.get("updated_at")),
                    raw_score=hit.get("score"),
                    state=m.get("state") or "inferred",
                    lifecycle=m.get("lifecycle") or "active",
                    semantic_type=m.get("semantic_type") or "fact",
                    evidence=ev,
                ))
        except Exception:
            # 检索失败不阻塞对话；本轮不注入记忆
            return {"sel": sel, "hist_lines": hist_lines, "mems_count": mems_count,
                    "hist_omitted": 0}

        # ---------- ②③ 闸门 + 装填 ----------
        sel = memory_select.select(cands, budget=q.budget,
                                   corpus_size=len(mems))

        # ============ 历史兜底（messages 源，另一条通道） ============
        # 记忆一条都没命中的时候，历史里仍可能有答案 —— 尤其"抽取器漏掉了
        # 某个实体"这种场景，正是兜底通道存在的意义。
        hist_lines, omitted = self._history_evidence(q, store=store, memory_extractor=memory_extractor)
        return {"sel": sel, "hist_lines": hist_lines, "mems_count": mems_count,
                "hist_omitted": omitted}

    def _history_evidence(self, q: MemoryQuery, store=None, memory_extractor=None) -> tuple[list[str], int]:
        """问句提炼词搜完整对话历史（无损兜底）。

        排除 `exclude_session_id` + `seq <= exclude_max_seq` 的命中
        （= 调用方说「这段已在上下文里」）→ 不再重复返回。
        返回 (片段列表, 被排除的命中数)。
        SDD: A1.6-TC-N7 ④
        """
        if not q.include_history:
            return [], 0
        store = store if store is not None else self.store
        memory_extractor = (memory_extractor if memory_extractor is not None
                            else self.memory_extractor)
        try:
            terms = memory_extractor.expand_query(q.query)
        except Exception:
            terms = [q.query]
        hist_lines: list[str] = []
        seen: set[tuple] = set()
        omitted = 0
        try:
            # 查询包含明确的项目标识时，不能只凭「对比」「版本」命中。
            anchors = _query_anchors(q.query)
            for term in terms[:2]:
                hits = store.search(term, source="message", limit=8)
                taken = 0
                for h in hits:
                    # 排除「本轮已要发给模型的这段历史」（参数传进来的）
                    if (q.exclude_session_id is not None
                            and h["session_id"] == q.exclude_session_id
                            and h["seq"] <= q.exclude_max_seq):
                        omitted += 1
                        continue
                    key = (h["session_id"], h["seq"])
                    if key in seen:
                        continue
                    seen.add(key)
                    snippet = (h["snippet"] or "").strip()
                    if not snippet or not store.is_dialogue_message(*key):
                        continue
                    if not _related_history(q.query, snippet, anchors):
                        continue
                    line = f"- {snippet}"
                    if len("\n".join([*hist_lines, line])) > q.history_budget:
                        continue
                    hist_lines.append(line)
                    taken += 1
                    if taken == 2:
                        break

        except Exception:
            return [], omitted
        return hist_lines, omitted

    # ------------------------------------------------------------------
    # 写：IF-1
    # ------------------------------------------------------------------
    def ingest(self, history: list[dict], session_id: str, store=None, memory_extractor=None) -> tuple[int, int]:
        """把一段对话抽成 记忆 + Event + Evidence（写，A1.5 IF-1）。

        返回 (新增+覆盖数, 覆盖数)；任何失败都安全降级成 (0, 0)
        （内部 extractor 负责记事件日志）。
        SDD: A1.5-IF1-1, A1.5-IF1-2
        """
        me = memory_extractor if memory_extractor is not None else self.memory_extractor
        if me is None:
            return 0, 0
        st = store if store is not None else self.store
        try:
            return me.extract_from_history(history, session_id, store=st)
        except Exception:
            return 0, 0
