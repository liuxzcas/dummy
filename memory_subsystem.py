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
EXPANDED_RECALL_LIMIT = 32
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
        self.last_decisions = []

    # ------------------------------------------------------------------
    # 读：IF-2
    # ------------------------------------------------------------------
    @staticmethod
    def invalidated_retrieval():
        """Represent invalidated retrieval as an explicit gap, not a no-match."""
        return {"sel": memory_select.Selection(), "hist_lines": [], "mems_count": 0,
                "hist_omitted": 0, "memory_refs": {}, "history_refs": [],
                "coverage": {key: {"status": "source_error", "reasons": {},
                                   "binding_invalidated": True}
                             for key in ("memory", "history")}}

    def retrieve(self, q: MemoryQuery, store=None, memory_extractor=None, *, adoption_guard=None) -> dict[str, Any]:
        """召回 + 选择 + 历史兜底 → 结构化结果（**不**拼 prompt 文本、不注入）。

        返回 dict：
          sel        memory_select.Selection（picked / dropped / total_chars）
          hist_lines list[str]   历史兜底片段（messages 源）
          coverage   两路状态与丢弃计数，仅用于诊断，不能证明语义完整
          mems_count int         记忆库总条数
          hist_omitted int       因「已在上下文里」被排除的命中数（可选，给可见性用）

        SDD: A1.5-IF2-5, A1.5-IF2-6, A1.6-TC-N7 ④
        """
        store = store if store is not None else self.store
        sel = memory_select.Selection()
        hist_lines: list[str] = []
        # 旁路诊断只记录状态和数量，不包含原文、查询词或异常消息。
        coverage = {key: {"status": "not_requested", "reasons": {}}
                    for key in ("memory", "history")}
        references = []
        mem = coverage["memory"]
        try:
            mems = store.list_memories()
        except Exception:
            mems = []
            mem["status"] = "source_error"
        mems_count = len(mems)
        if not mems:
            if mem["status"] != "source_error":
                mem["status"] = "no_match"
            hist_lines, omitted = self._history_evidence(
                q, store=store, memory_extractor=memory_extractor, diagnostics=coverage["history"],
                references=references, adoption_guard=adoption_guard)
            return {"sel": sel, "hist_lines": hist_lines, "mems_count": 0,
                    "hist_omitted": omitted, "coverage": coverage, "history_refs": references}
        by_id = {m["id"]: m for m in mems}

        # ---------- ① 召回（memories 源） ----------
        cands: list[memory_select.Candidate] = []
        overflow_ref = None
        try:
            limit = max(0, q.recall_limit)
            hits = list(store.search(q.query, source="memory", limit=limit + 1, diagnostics=mem))
            mem["window_incomplete"] = len(hits) > limit
            # Include the overflow probe without adding it to the initial selection.
            if mem["window_incomplete"] and 0 < limit < EXPANDED_RECALL_LIMIT:
                row = by_id.get(hits[limit].get("seq"))
                if row and row.get("lifecycle") == "active" and row.get("version_id") is not None:
                    mid, version = row["id"], row["version_id"]
                    overflow_ref = (mid, version, len(store.list_evidence(mid, version_id=version)))
            mem["evidence_errors"] = 0
            for hit in hits[:limit]:
                m = by_id.get(hit.get("seq"))
                if m is None:
                    continue
                # MIG-5（A1.5 IF-2-C2/C3）：带状态 + 带证据
                try:
                    vid = m.get("version_id")
                    ev = store.list_evidence(m["id"], version_id=vid) if vid is not None else []
                except Exception:
                    mem["evidence_errors"] += 1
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
                    version_id=vid, constraints=m.get("constraints") or "",
                    evidence=ev,
                ))
        except Exception:
            mem["status"] = "source_error"
        else:
            sel = memory_select.select(cands, budget=q.budget, corpus_size=len(mems))
            reasons = sel.reason_summary()
            mem["reasons"] = reasons
            mem["missing_evidence"] = sum(not c.evidence for c in sel.picked)
            if mem["evidence_errors"] or mem.get("fts_errors"):
                mem["status"] = "source_error"
            elif mem["window_incomplete"]:
                mem["status"] = "window_incomplete"
            elif any(why == "近似重复" and all((c.fact, c.constraints) != (x.fact, x.constraints)
                                                for x in sel.picked)
                     for c, why in sel.dropped):
                # 只能证明不同表述被省略，不能推断同一主体或语义冲突。
                mem["status"] = "review_group"
            elif any(k in reasons for k in ("超预算", "超条数上限", "低置信", "低相关", "匹配太弱")):
                mem["status"] = "partial_group"
            elif sel.picked:
                mem["status"] = "available"
            else:
                mem["status"] = "no_match"

        hist_lines, omitted = self._history_evidence(
            q, store=store, memory_extractor=memory_extractor, diagnostics=coverage["history"],
            references=references, adoption_guard=adoption_guard)
        return {"sel": sel, "hist_lines": hist_lines, "mems_count": mems_count,
                "overflow_ref": overflow_ref if overflow_ref and len(cands) == limit else None,
                "memory_refs": {c.id: (by_id[c.id].get("version_id"), len(c.evidence))
                                for c in sel.picked},
                "hist_omitted": omitted, "coverage": coverage, "history_refs": references}

    def expand_current(self, text, store=None, limit=EXPANDED_RECALL_LIMIT):
        """只读复查当前记忆。保留去重前的其他表述，不放宽质量与生命周期门槛。"""
        store = store if store is not None else self.store
        result = self.retrieve(MemoryQuery(text, include_history=False,
                                           recall_limit=limit, budget=4096), store=store)
        return self.expansion_candidates(result)

    @staticmethod
    def expansion_candidates(result, *, allow_truncated=False):
        """首次命中和复查共用同一质量门槛。"""
        status = result["coverage"]["memory"]["status"]
        if status in ("source_error", "no_match") or (status == "window_incomplete" and not allow_truncated):
            return status, []
        sel = result["sel"]
        if any(reason in ("低相关", "低置信", "匹配太弱") for _, reason in sel.dropped):
            return "partial_group", []
        eligible = sel.picked + [c for c, why in sel.dropped
                                 if why in ("近似重复", "超预算", "超条数上限")]
        if not eligible:
            return "no_match", []
        return ("review_group" if len(eligible) > 1 else "available"), eligible

    def lookup_history(self, query, store=None):
        """显式查询仅使用给定文本，不调用扩词模型。"""
        diag, refs = {}, []
        lines, _ = self._history_evidence(query, store=store, diagnostics=diag,
                                          references=refs, literal=True)
        if diag["status"] != "available":
            return diag["status"], [], []
        return diag["status"], lines, refs

    def _history_evidence(self, q: MemoryQuery, store=None, memory_extractor=None,
                          diagnostics=None, references=None, literal=False, adoption_guard=None) -> tuple[list[str], int]:
        """问句提炼词搜完整对话历史（无损兜底）。

        排除 `exclude_session_id` + `seq <= exclude_max_seq` 的命中
        （= 调用方说「这段已在上下文里」）→ 不再重复返回。
        返回 (片段列表, 被排除的命中数)。
        SDD: A1.6-TC-N7 ④
        """
        diag = diagnostics if diagnostics is not None else {}
        reasons = diag.setdefault("reasons", {})
        if not q.include_history:
            return [], 0
        store = store if store is not None else self.store
        memory_extractor = (memory_extractor if memory_extractor is not None
                            else self.memory_extractor)
        if adoption_guard is not None and not adoption_guard():
            diag["status"] = "source_error"
            diag["binding_invalidated"] = True
            return [], 0
        try:
            terms = (memory_extractor.expand_query(q.query)
                     if memory_extractor and not literal else [q.query])
        except Exception:
            diag["expansion_fallback"] = True
            terms = [q.query]
        if adoption_guard is not None and not adoption_guard():
            diag["status"] = "source_error"
            diag["binding_invalidated"] = True
            return [], 0
        hist_lines: list[str] = []
        seen: set[tuple] = set()
        omitted = 0
        try:
            # 查询包含明确的项目标识时，不能只凭「对比」「版本」命中。
            anchors = _query_anchors(q.query)
            if len(terms) > 2:
                diag["window_incomplete"] = True
            for term in terms[:2]:
                hits = list(store.search(term, source="message", limit=9, diagnostics=diag))
                if len(hits) > 8:
                    diag["window_incomplete"] = True
                taken = 0
                for pos, h in enumerate(hits[:8]):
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
                    stamp = store.dialogue_stamp(*key)
                    if not snippet or not stamp:
                        continue
                    if not _related_history(q.query, snippet, anchors):
                        continue
                    line = f"- {snippet}"
                    if len("\n".join([*hist_lines, line])) > q.history_budget:
                        reasons["超预算"] = reasons.get("超预算", 0) + 1
                        continue
                    hist_lines.append(line)
                    if references is not None:
                        references.append((*key, stamp))
                    taken += 1
                    if taken == (8 if literal else 2):
                        if pos + 1 < len(hits):
                            diag["window_incomplete"] = True
                        break

        except Exception:
            diag["status"] = "source_error"
            return [], omitted
        if diag.get("fts_errors"):
            diag["status"] = "source_error"
        elif diag.get("window_incomplete"):
            diag["status"] = "window_incomplete"
        elif reasons:
            diag["status"] = "partial_group"
        else:
            diag["status"] = "available" if hist_lines else "no_match"
        return hist_lines, omitted

    # ------------------------------------------------------------------
    # 写：IF-1
    # ------------------------------------------------------------------
    def ingest(self, history: list[dict], session_id: str, store=None, memory_extractor=None, *, adoption_guard=None) -> tuple[int, int]:
        """把一段对话抽成 记忆 + Event + Evidence（写，A1.5 IF-1）。

        返回 (新增+覆盖数, 覆盖数)，最近一次串行调用逐候选结果见 last_decisions。
        任何失败都安全降级成 (0, 0)
        （内部 extractor 负责记事件日志）。
        SDD: A1.5-IF1-1, A1.5-IF1-2
        """
        self.last_decisions = []
        me = memory_extractor if memory_extractor is not None else self.memory_extractor
        if me is None:
            return 0, 0
        st = store if store is not None else self.store
        try:
            options = {"adoption_guard": adoption_guard} if adoption_guard is not None else {}
            counts = me.extract_from_history(history, session_id, store=st, **options)
            decisions = getattr(me, "last_decisions", None)
            if isinstance(decisions, list):
                self.last_decisions = list(decisions)
            return counts
        except Exception:
            return 0, 0
