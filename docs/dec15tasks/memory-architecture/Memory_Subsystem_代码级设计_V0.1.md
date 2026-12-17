# Memory Subsystem 代码级设计 V0.1

- **这是什么**：**代码级设计**（表结构 / 函数签名 / 数据流）——A4（SRS）之后、实现期的那一层。
- **上游**：A1.3 对象、A1.4 流程、A1.5 边界/接口、A4 SRS + 验收标准、A3 迁移（MIG-1..4 已做）
- **状态**：随 MIG-1..4 的代码**边做边定**后补写的（2026-12-16）
- **写法**：按 SDD —— 每条引最终规范 ID；代码处已有 `# SDD:` 引用

> **为什么需要这份**：A1~A4 是「规范/需求」，MIG 是「迁移步骤」——**中间缺一层「代码长什么样」**。
> 没有它，后面每个 MIG 都是各写各的。这份把「已经写下的那些代码级决定」对齐、落纸。

---

## 1. 表结构（当前 schema，实查）

### 1.1 `memories`（**扩了 4 列** — MIG-3 + MIG-4）

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | INTEGER PK | |
| `session_id` | TEXT | |
| `fact` | TEXT | 主张（原子） |
| `category` | TEXT | **主题**分类（偏好/项目/技术/其他）——**≠** semantic_type |
| `confidence` | REAL | |
| `created_at` / `updated_at` | TEXT | |
| `hits` | INTEGER | 检索命中计数 |
| `source` | TEXT | `user_said` / `model_inferred` / `unknown` |
| **`state`** | TEXT | **MIG-3**：Confirmed / Inferred（默认 `inferred`） |
| **`lifecycle`** | TEXT | **MIG-3**：active / historical / invalid / pending（默认 `active`） |
| **`semantic_type`** | TEXT | **MIG-4**：fact/intent/plan/preference/commitment/opinion/guess（默认 `fact`） |
| **`constraints`** | TEXT | **MIG-4**：上下文约束（原文照录，可空） |

老库（没有后 4 列）→ 打开时 `_add_column_if_missing` 自动补列（幂等）。
**SDD**：`A1.3-OBJ3-1`（原子）、`A1.3-OBJ3-2`（不丢条件）、`A1.3-OBJ3-4`（语义类型≠category）、`A1.3-OBJ5-3`（4 种状态）

### 1.2 新增的表

| 表 | 列 | 对应对象 |
|---|---|---|
| `events` | `id, session_id, kind, content, occurred_at, recorded_at, source` | **OBJ-1 Event**（MIG-4） |
| `evidence` | `id, memory_id, event_id, snippet, kind(direct/indirect/inferred), strength, created_at` | **OBJ-2 Evidence**（MIG-3） |
| `memory_versions` | `id, memory_id, fact, category, confidence, source, state, lifecycle, created_at, superseded_by` | **OBJ-4 Version**（MIG-3，**还没有写入逻辑**） |
| `entities` | `id, name, entity_type, description, aliases, created_at` | **OBJ-6 Entity**（MIG-3，**还没有写入逻辑**） |

**索引**：`idx_evidence_memory`、`idx_memory_versions_memory`、`idx_entities_name`、`idx_events_session`

**注**：`memory_versions` / `entities` 目前**只是建了表**（MIG-3 只加表）；写入逻辑=MIG 后续。

---

## 2. 函数签名（当前实现）

### 2.1 `session_store.SessionStore`（数据层）

```python
add_memory(session_id, fact, category="general", confidence=0.8,
           replace_id=None, source="unknown",
           semantic_type="fact", constraints="") -> int
list_memories() -> list[dict]      # 带 semantic_type / constraints / state / lifecycle
add_event(session_id, content, kind="message", source="", occurred_at="") -> int
add_evidence(memory_id, event_id, snippet="", kind="direct", strength="weak") -> int
list_evidence(memory_id) -> list[dict]
```

**SDD**：`A1.3-OBJ1-1`、`A1.3-OBJ1-2`、`A1.3-OBJ2-1`、`A1.3-OBJ2-3`、`A1.3-OBJ3-3`

### 2.2 `memory.MemoryExtractor`（抽取层）

```python
expand_query(question) -> list[str]                 # 问句 → 检索词
extract_from_history(history, session_id) -> (n, conflicts)
```
`extract_from_history` 现在的行为（MIG-4）：
1. `EXTRACT_PROMPT` → LLM → `parse_facts_response`（每条：fact/category/source/confidence/replace_id/**semantic_type**/**constraints**）
2. **落 1 条 Event**（`add_event`，content=对话摘要）
3. 每条 fact → `add_memory`（带 semantic_type/constraints）→ **`add_evidence(mid, event_id)`**（`user_said`→direct / 否则 inferred）

### 2.3 `core.DummyAgent`（装配层）

```python
recall_memories(user_input) -> dict       # MIG-2 拆出来的「只召回」
    # 返回 {"sel": Selection, "hist_lines": list[str], "mems_count": int}
_inject_memories(user_input) -> None      # 调 recall_memories → 只做注入
_retrieve_history_evidence(user_input) -> list[str]   # MIG-1: 排除「已在 history 里」
```
**SDD**：`A1.5-IF2-5`、`A1.5-IF2-6`（MIG-2）、`A1.6-TC-N7` ④（MIG-1）

### 2.4 `memory_select` / `confidence`（未改，原样）

- `memory_select.select(cands, budget, corpus_size) -> Selection`（三道闸门：相关性/置信/近似重复）
- `confidence.blend(source, confidence, hits, updated_at) -> float`

---

## 3. 数据流（当前）

```
用户在 dummy 里说话
      │
      ▼  DummyAgent.chat()
  _inject_memories(user_input)            ← 每轮（在 _append_user_turn 之前）
      │
      ├─ recall_memories(user_input)           [MIG-2 新]
      │     ├─ session_store.list_memories()
      │     ├─ session_store.search(user_input, source="memory")
      │     ├─ memory_select.select(...)
      │     └─ _retrieve_history_evidence()    [MIG-1 过滤]
      │
      └─ _inject_section("已知事实(记忆):" …) / ("相关历史记录:" …)
             ↓ 写进 history[0] (system)
  ... LLM 调工具循环 ...
  回答后 → _extract_memories()
             └─ memory_extractor.extract_from_history(history, sid)
                   ├─ add_event(...)  [MIG-4]  → events
                   └─ add_memory(..., semantic_type, constraints) → memories
                        └─ add_evidence(mid, event_id, ...)  [MIG-4] → evidence
```

---

## 4. 与 A1.x 的对应（追溯）

| 设计 | 规范 | 代码 |
|---|---|---|
| 召回与注入分开 | `A1.5-IF2-5` / `IF-2-C7` | `core.recall_memories` / `_inject_memories` |
| 历史兜底不重复 | `A1.6-TC-N7` ④ | `_retrieve_history_evidence` 的 seq 过滤 |
| Event / Evidence | `A1.3-OBJ1-*` / `A1.3-OBJ2-*` | `events` / `evidence` 表 + `add_event` / `add_evidence` |
| 语义类型 / 约束 | `A1.3-OBJ3-2` / `A1.3-OBJ3-4` | `memories.semantic_type` / `constraints` |
| 状态（state / lifecycle） | `A1.3-OBJ5-3` | `memories.state` / `lifecycle` 列 |

---

## 5. 还没做的（MIG-5..8）

| MIG | 要做什么 | 现状 |
|---|---|---|
| `MIG-5` | 改造检索（`memory_select` 加状态区分 / 证据 / 预算） | `memory_select` 未改 |
| `MIG-6` | 治理（delete → 降级/归档/遗忘 三分 + 审计） | 只有 `delete_memory` |
| `MIG-7` | 主动认知（新增 Proactive → CognitiveEvent） | 无 |
| `MIG-8` | 与 Task Runtime 交互 | 无 Task Runtime |

**另**：`memory_versions` / `entities` 表**已建、无读写逻辑**（属后续）。

---

## 6. 出典

- A1.3 / A1.4 / A1.5 / A4 / A3（`MIG-1..4`）
- 代码：`session_store.py` / `memory.py` / `core.py` / `memory_select.py` / `confidence.py`
