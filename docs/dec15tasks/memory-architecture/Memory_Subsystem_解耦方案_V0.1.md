# Memory Subsystem 解耦方案 V0.1

- **日期**：2026-12-17（MIG-1..4 之后、MIG-5 之前）
- **背景**：发现「Memory Subsystem 是通过 `core.py` 的装配机制和 dummy 本体耦合的」——
  担心多点耦合会拖累 Memory 的开发（MIG-5..7）。
- **结论（先行）**：**不重写 Context Assembler；先立「窄边界」——门面 + 适配 + 守卫。**
- **写法**：按 SDD —— 引最终规范 ID
- **依据**：`Memory_Subsystem_与dummy耦合说明_V0.1.md`（耦合点）+ A1.5（IF-1..IF-4）

> **两份外部建议的取舍**（Gemini / GPT6.3）见 §7。

---

## 0. 一句话

**Memory 现在的「逻辑」是独立模块（`memory.py` / `memory_select.py` / `confidence.py`，不 import core）；
但「装配」（读的编排、写的触发）长在 `core.DummyAgent` 里。**
→ **不改 Assembler，也不让 Memory 绑 `core` 细节**：加一层**门面 + 薄适配 + 守卫**，把「编排」搬出 core。

---

## 1. 审查：耦合点逐条判「必要 / 该解」

**先分清两种依赖**：
- **必要的**（架构上就应该有）：Memory 和 Runtime 本来就要交互（A1.5 已给了 IF）
- **该解的**：Memory 依赖 **`core` 的实现细节**（`self.history` / `history[0]` 文本拼装 / `_inject_section`）

| # | 耦合点（现状，core.py） | 性质 | 判 |
|---|---|---|---|
| C1 | `_chat_impl` 里 `_inject_memories(user_input)`（797） | 每轮 → 读记忆 | **必要**（IF-2 的调用） |
| C2 | `_inject_memories` 直接读/写 `self.history`（`history[0]`）+ `_inject_section` + `ui.raw` | **实现细节** | 🔴 **该解** |
| C3 | `_inject_memories` 依赖 `MEMORY_BLOCK_BUDGET=400` 等硬编码 | 装配策略 | 🟡 移出门面（策略在适配层） |
| C4 | `_retrieve_history_evidence` 读 **`self.history` / `self.current_session_id`**（MIG-1 的过滤） | **实现细节** | 🔴 **该解**（改成参数传进来） |
| C5 | `_extract_memories`（1269 / 1285 两个调用点）调 `memory_extractor.extract_from_history(self.history, sid)` | 写触发 | **必要**（IF-1 的调用） |
| C6 | `__init__`：`self.memory_extractor = MemoryExtractor(self.llm, self.session_store)` | 构造 | 必要（门面要拿 store/llm） |
| C7 | `main.py` `/memories` 直接调 `agent.session_store`（绕过 MemoryExtractor） | CLI 入口 | 🟡 可留（CRUD），但应走门面 |
| C8 | `session_store.search(source="memory")` 与 messages/lessons **共用 FTS** | 共享底层 | **必要**（不是问题） |

**结论**：**该解的是 C2 / C4（2 处）**——Memory 依赖了 `core` 的 `history[0]` 文本拼装 和 `len(self.history)`。
**C1/C5/C6/C8 是架构上该有的**（Runtime ↔ Memory 的交互），不是要消灭的耦合。

> **重点**：**要解的不是「Memory 与 Runtime 的联系」，而是「Memory 依赖 core 的实现细节」**。
> 这两者不同 —— 这个区分是本方案的核心。

---

## 2. 目标形状

```
┌────────────── core.DummyAgent（Agent Runtime） ──────────────┐
│  _chat_impl …                                                 │
│     ├─ _inject_memories(user_input)      ← 薄适配（<20 行）   │
│     └─ _extract_memories()               ← 薄适配（<20 行）   │
│                                                               │
│   （适配层只干：打包 query / 把结果压成 history[0] 文本 / ui.raw）│
└──────────────────────┬────────────────────────────────────────┘
                       │  MemoryQuery（结构化）  ▲ RetrieveResult（结构化）
                       ▼                        │
┌────────────────────── MemorySubsystem 门面（新：memory_subsystem.py）──┐
│  ingest(...)    → IF-1（写）                                            │
│  retrieve(query) → IF-2（读；含 history 排除参数）                      │
│  poll_cognitive_events() → IF-3（主动认知）                             │
│  task_semantics(...) → IF-4（Task Runtime 交互）                        │
│   ── 内部：memory_extractor / memory_select / confidence / store       │
└─────────────────────────────────────────────────────────────────────────┘
```

**门面不认识 `core`、不认识 `history[0]`、不 `import ui`** —— 只认**结构化入参/出参**。

---

## 3. 接口 —— **直接用 A1.5 的 IF-1..IF-4**（不新造契约）

**不发明新的「Memory Integration Contract」**：A1.5 已给了 4 条 IF（**契约 = IF-1..IF-4**）。
→ 门面的方法**一一对应**：

| 门面方法 | 对应 IF | 现在在哪 |
|---|---|---|
| `ingest(...)` | `IF-1` / `A1.5-IF1-1`（Runtime → Memory） | `core._extract_memories`（写触发） |
| `retrieve(query)` | `IF-2` / `A1.5-IF2-1`（Runtime/Assembler → Memory） | `core.recall_memories` + `_retrieve_history_evidence` |
| `poll_cognitive_events()` | `IF-3` / `A1.5-IF3-1`（Memory → Runtime） | **无**（MIG-7 做） |
| `task_semantics(...)` | `IF-4` / `A1.5-IF4-1`（Memory ↔ Task Runtime） | **无**（MIG-8 做） |

### 3.1 `retrieve(query)` 的入参 —— **把 `history` 排除量当参数传**

**现在**：`_retrieve_history_evidence` 读 `self.current_session_id` + `len(self.history)`。
**改成**：`MemoryQuery` 里显式传：

```python
@dataclass
class MemoryQuery:
    query: str
    exclude_session_id: str | None = None   # 「这段历史已在 history 里」
    exclude_max_seq: int = 0                # seq <= 这个 → 不返回
    budget: int = 400                       # 调用方可限制规模（IF-2-C5）
```

→ **Memory 就不知道 `DummyAgent.history` 的存在**（C4 解掉）。

**返回值**：结构化（每条记忆 + 证据 + 状态 + 相关性），**不是**拼好的字符串。
**文本拼装（`已知事实(记忆):` 那段）留给适配层**（C2 解掉）。

---

## 4. 要做的 3 件事（按序）

### 4.1 `memory_subsystem.py` 门面（新）

- `class MemorySubsystem`：构造拿 `(store, llm)`；**不 import `core` / `ui`**
- 方法：`retrieve(query) -> RetrieveResult`（先做这个）+ `ingest(...)`
- 底层仍用 `memory.py` / `memory_select.py` / `confidence.py` / `session_store`

### 4.2 `core.py` 留「哑巴适配器」

- `_inject_memories(user_input)`：打包 `MemoryQuery` → `self.memory.retrieve(q)` → 把 `RetrieveResult`
  压成当前格式（`已知事实(记忆):` / `相关历史记录:`）→ `_inject_section` + `ui.raw`
- `_extract_memories()`：`self.memory.ingest(self.history, self.current_session_id)`
- **`agent.recall_memories` 可先留一层代理**（兼容现有测试）→ 以后再删

### 4.3 守卫（AST，照 `test_autopilot_interrupt.py` 的写法）

| 守卫 | 查 |
|---|---|
| `memory_subsystem.py`（+ memory.py / memory_select.py / confidence.py）**禁止 `import core`** | AST import 检查 |
| `core.py` **不直接** 调 `memory_select` / `confidence` / `add_event` / `add_evidence` 等底层 | 只许调 `self.memory.*` |
| `_retrieve_history_evidence` 不再读 `self.history` | 检查 C4 没回潮 |

---

## 5. 顺序（接 MIG-4，新增一个 `MIG-4.5`）

| 步骤 | 做什么 | 判 |
|---|---|---|
| **`MIG-4.5`** ✅ 已完成（12-17） | 建 `memory_subsystem.py` 门面（把 `recall_memories` + `_retrieve_history_evidence` 的**编排**搬进去） | 现有测试还绿 |
| **`MIG-4.6`** | `core` 改薄适配 + `recall_memories` 留代理 | |
| **`MIG-4.7`** | 加守卫（AST） | 守卫能抓 |
| 然后 | `MIG-5`（检索加状态/证据/预算）—— **在门面里做，不碰 core** | |

**MIG-4.5 做了的**：`memory_subsystem.py`（`MemorySubsystem` + `MemoryQuery`：`retrieve` / `_history_evidence` / `ingest`）；
`core.recall_memories` / `_retrieve_history_evidence` 改成薄适配（组 `MemoryQuery` → 调门面）；
core 删掉 `import memory_select` / `confidence`（不再直接调）；`tests/test_memory_subsystem.py`（4 条，含「门面不 import core」守卫）。

**预计受影响的现有测试**（我查了）：
- `tests/test_memory.py`：`recall_memories`（5 处）/ `_inject_memories`（8 处）
- `tests/test_memory_source.py`：`_inject_memories`（经 `_inject()` 走生产路径）+ `_retrieve_history_evidence = lambda q: []`
- `tests/test_finish_reason.py`：monkeypatch `_extract_memories`（3 处）

→ **`_inject_memories` / `_extract_memories` 这两个方法名要保留**（是 core 的适配层，测试直接在调它们），
所以「搬走的只是编排」，方法还在。

---

## 6. 不做的（防止范围爆炸）

| 不做 | 为什么 |
|---|---|
| **不重写 Context Assembler**（四区那一套） | 另一条线；等 Memory 稳定了再说 |
| **不拆 session_store.py**（1600+ 行） | 不阻塞；门面内部照用 |
| 不建事件总线 / 微服务 | 过度 |
| 不让 Memory 自己维护模型上下文 | 不是它的职责（A1.5） |

---

## 7. 两份外部建议的取舍（Gemini / GPT6.3）

| 点 | Gemini | GPT6.3 | 本方案 |
|---|---|---|---|
| 大方向 | 不重写 Assembler，立 Port/Adapter | 不重写；先建稳定契约 | **同** |
| 契约 | 「对应 A1.5 的 IF-1/2/3」 | 新造「Memory Integration Contract」（3 类） | **用 A1.5 的 IF-1..IF-4**（已有，不新造）；GPT 的 3 类=我们 IF-1/2/3，**少了 IF-4** |
| 是否立刻动代码 | 是（`MIG-4.5` 马上抽） | **先审 + 写《解耦方案》** | **先审+写这份**，再动（**采纳 GPT 的顺序**） |
| 守卫 | AST（memory 不 import core） | — | ✅ 采纳 |
| 遗漏 | 没提 `/memories` 绕过；没提 `_extract_memories` 有 2 个调用点 | 没读到仓库（自己承认） | 本方案已补（§1 C1~C8） |

---

## 8. 出典

- `Memory_Subsystem_与dummy耦合说明_V0.1.md`（耦合点 + 图）
- `Memory_Subsystem_职责边界与接口约束_V0.1.md`（A1.5：IF-1..IF-4）
- `Memory_Subsystem_代码级设计_V0.1.md`
- `Memory_Subsystem_现有工程资产映射与迁移_V0.1.md`（A3：MIG-*）
- 外部建议：`D:\smwsz\dummy解耦合.txt`（Gemini / GPT6.3）
