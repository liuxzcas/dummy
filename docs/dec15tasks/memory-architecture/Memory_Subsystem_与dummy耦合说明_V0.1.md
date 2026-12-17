# Memory Subsystem ↔ dummy 的耦合说明 V0.1

- **这是什么**：**Memory Subsystem 与现有 dummy 的耦合点**（谁调谁、在哪、时序）+ 图示
- **日期**：2026-12-16（MIG-1..4 之后）
- **为什么要**：A1~A4 / 代码级设计说的是「子系统自己长啥样」；这份说
  「**它怎么挂在 dummy 上**」——改它会波及哪儿

---

## 0. 一句话

**Memory Subsystem 现在不是一个「独立组件」——它长在 `core.DummyAgent` 里**（7 个 `_` 开头的方法 + 1 个 `MemoryExtractor`）。
**耦合点 = 1 个对象（`self.memory_extractor`）+ 2 个模块（`memory_select` / `confidence`）+ 1 张表族（`SessionStore` 里的 memories 相关）。**

---

## 1. Memory Subsystem 的组成（在哪）

| 件 | 文件 | 是什么 |
|---|---|---|
| `MemoryExtractor` | `memory.py` | `expand_query`（问句→检索词）+ `extract_from_history`（对话→记忆） |
| `memory_select` | `memory_select.py` | 三道闸门（相关性 / 置信 / 近似重复）+ 装填 |
| `confidence` | `confidence.py` | 置信度结构规则（`blend`） |
| `SessionStore`（memories 相关） | `session_store.py` | `memories` / `events` / `evidence` 表 + `search`（FTS） |
| **装配（`core.DummyAgent` 的方法）** | `core.py` | `recall_memories` / `_inject_memories` / `_retrieve_history_evidence` / `_extract_memories` |

> **注意**：`lessons.py` / `_inject_lessons` / `_learn_from_correction` 是**另一套**（「教训」= 规则），
> **不属于** Memory Subsystem（A1.1/A1.2 从未提 lessons）。它们并列，别混。

---

## 2. 耦合点清单（core 里哪些地方碰它）

### 2.1 每轮对话开始：注入（读）

| 位置（core.py） | 做什么 |
|---|---|
| `_chat_impl` 里：`_inject_memories(user_input)` | → `recall_memories` → `_inject_section("已知事实(记忆):" …)` + `("相关历史记录:" …)` 写进 `history[0]` |
| `_chat_impl` 的 `_inject_*` 顺序 | `_inject_cwd` → `_inject_workspace` → `_inject_skills` → **`_inject_memories`** → `_inject_lessons` → `_inject_datetime` |

**时序要点**（`_chat_impl`）：**`_inject_memories` 在 `_append_user_turn` 之前** →
所以 `len(self.history)` 正好是「上一轮已发给模型的长度」（MIG-1 的过滤用的就是它）。

### 2.2 对话结束：抽取（写）

| 位置（core.py） | 做什么 |
|---|---|
| `_extract_memories()`（回答后、截断判断后） | → `memory_extractor.extract_from_history(history, sid)` → **Event + Memory + Evidence** |
| 有 2 个调用点 | 正常回答后 / 「轮次用尽交回」时 |

### 2.3 构造：对象怎么来的

| 位置 | 做什么 |
|---|---|
| `DummyAgent.__init__`：`self.memory_extractor = MemoryExtractor(self.llm, self.session_store)` | 绑 `llm` + `session_store` |
| `import confidence as confidence_mod` / `import memory_select` | 模块级依赖 |

### 2.4 入口（用户可见）

| 入口 | 做什么 |
|---|---|
| `main.py`：`/memories` → `handle_memories_command(user_input, agent.session_store)` | 列/删记忆（**直接操作 session_store，不走 MemoryExtractor**） |
| `main.py` 主循环 | 每轮 `agent.chat(user_input)` → 触发上面 2.1 / 2.2 |

### 2.5 共享的底层

| 共享 | 说明 |
|---|---|
| `session_store.search(..., source="memory")` | **和 messages/lesson 共用** FTS 基建（`fts_en` / `fts_zh`） |
| `session_store._SRC_TEXT` / FTS 的 source 枚举 | 新的 `events` / `evidence` 表**还没进 FTS** |

---

## 3. 图示

### 3.1 总览（dummy ↔ Memory）

```
┌─────────────────────────── dummy (main.py) ───────────────────────────┐
│                                                                       │
│   用户输入 ──▶ agent.chat(user_input)                                  │
│                    │                                                  │
│                    ▼                                                  │
│        ┌───────── core.DummyAgent ─────────┐                          │
│        │  _chat_impl()                      │                          │
│        │    ├─ _inject_cwd/workspace/skills │                          │
│        │    ├─ _inject_memories  ◀──┐       │  ← 读（2.1）             │
│        │    ├─ _inject_lessons      │       │                          │
│        │    ├─ _inject_datetime     │       │                          │
│        │    ├─ _append_user_turn    │       │                          │
│        │    └─ LLM 工具循环 ...     │       │                          │
│        │          └─ _extract_memories ────┤  ← 写（2.2）             │
│        │                                  │                          │
│        │  self.memory_extractor ──────────┘                          │
│        └──────────────┬───────────────────┘                          │
│                       │                                               │
│   ┌───────────────────▼───────────────────────────────────────────┐   │
│   │              Memory Subsystem（现在的形状）                     │   │
│   │                                                               │   │
│   │  core 内: recall_memories / _inject_memories /               │   │
│   │           _retrieve_history_evidence / _extract_memories      │   │
│   │  memory.py: MemoryExtractor(expand_query, extract_from_history)│   │
│   │  memory_select.py: select / Candidate / Selection             │   │
│   │  confidence.py: blend                                          │   │
│   └───────────────────┬───────────────────────────────────────────┘   │
│                       ▼                                               │
│   ┌──────────────── session_store（SQLite） ──────────────────────┐   │
│   │ memories  events  evidence  memory_versions  entities  ...    │   │
│   │  （+ messages / lessons 共用 FTS）                            │   │
│   └───────────────────────────────────────────────────────────────┘   │
└───────────────────────────────────────────────────────────────────────┘
```

### 3.2 一轮对话里 Memory 的调用时序

```
user_input
   │
   ├─ _inject_memories ─▶ recall_memories
   │                         ├─ list_memories()
   │                         ├─ search(source="memory")
   │                         ├─ memory_select.select()
   │                         └─ _retrieve_history_evidence()  ← MIG-1 过滤
   │                       ─▶ _inject_section("已知事实(记忆):" …)
   │                          _inject_section("相关历史记录:" …)
   │
   ├─ _append_user_turn(user_input)          ← history 追加
   ├─ (LLM 工具循环) ...
   ├─ _extract_memories()
   │     └─ MemoryExtractor.extract_from_history(history, sid)
   │           ├─ add_event(...)                       → events
   │           ├─ add_memory(..., semantic_type, …)     → memories
   │           └─ add_evidence(mid, event_id, …)        → evidence
   ▼
final_text
```

---

## 4. 「耦合」的程度——够不够松？

| 维度 | 现状 | 说明 |
|---|---|---|
| **代码位置** | ❌ **装配长在 `core.DummyAgent` 里** | 7 个 `_` 方法；**没有独立组件/模块** |
| **调用方向** | ✅ core → memory（单向） | memory 模块**不 import core**（除了传进来的 store/llm） |
| **接口** | 🟡 `recall_memories` 返回 dict（MIG-2 拆出来的） | 「召回」与「注入」已分开——但都在 **core 的类里** |
| **共享底层** | 🟡 共用 `SessionStore` + FTS | memories/messages/lessons 共用 `fts_en`/`fts_zh` |
| **入口** | 🟡 `/memories` 直接调 `agent.session_store` | **绕过** MemoryExtractor（只 CRUD，不抽取） |

**一句话**：**「逻辑上分开了，物理上还在一起」** —— 模块级是独立的（memory.py / memory_select.py / confidence.py），
**但装配（读的编排、写的触发）仍在 core 里**。

---

## 5. 改哪些地方会波及（改动影响面）

| 改这里 | 会波及 |
|---|---|
| `memory.py`（EXTRACT_PROMPT / parse / extract_from_history） | 抽取产出 → `memories` / `events` / `evidence` 表 |
| `memory_select.select` | 召回：`recall_memories` |
| `core._inject_memories` | 注入 system[0] → **prompt cache 前缀**（每轮变 → 命中率） |
| `session_store` 的 memories 相关 | `fts_*` 索引、`search`、`/memories` CLI |
| 加/删 `memories` 列 | 老库迁移（`_add_column_if_missing`）、`list_memories` 调用方 |

**注意**：`_inject_memories` 在 `_inject_skills` 之后——**注入的内容变了会打掉之后的前缀缓存**
（见 `_chat_impl` 的注释：静态在前、动态在后、日期最后）。

---

## 6. 还没接上的（A1 设计 vs 现状）

| A1 设计要的 | 现状 |
|---|---|
| Memory 是**独立组件**（COMP-1..8） | ❌ 全在 core 里 |
| **Context Assembler** 独立（决定怎么用） | ❌ 就是 `core._inject_*` 自己注入 |
| **Task Runtime**（任务状态权威） | ❌ 无 |
| `Proactive`（主动认知） | ❌ 无 |
| `state` / `lifecycle` 参与检索 | ❌ 列已加（MIG-3），`memory_select` 还没用 |

---

## 7. 出典

- `Memory_Subsystem_代码级设计_V0.1.md`（表/函数签名）
- `Memory_Subsystem_总体架构设计_V0.1.md`（A2：COMP-* / IF-*）
- `Memory_Subsystem_职责边界与接口约束_V0.1.md`（A1.5：BOUND / IF）
- 代码：`core.py`（`_chat_impl`、`_inject_*`、`_extract_memories`、`recall_memories`）、
  `memory.py`、`memory_select.py`、`confidence.py`、`session_store.py`、`main.py`
