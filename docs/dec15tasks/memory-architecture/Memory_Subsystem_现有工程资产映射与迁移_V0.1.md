# Memory Subsystem 现有工程资产映射与迁移 V0.1（A3）

- **阶段**：A3 — 现有工程资产映射与迁移
- **上游**：A1（基线/能力/对象/流程/边界/用例）、A2（总体架构）
- **定位（设计基线 §9）**：**评估现有实现，决定复用 / 替换 / 废弃**
- **写法**：按 `SDD-规范驱动开发的做法.md` —— 每条**带编号 + 验收 + 来源**
- **边界**：**只决定「每份现有资产怎么办」**；不写具体实现代码；**不定**存储选型（A2 已留白）

---

## 0. 一句话

**现有资产 16 件 → 分三类**：**复用**（留着）/ **改**（改造成目标态）/ **废弃**（删）。
**没有任何一件可以「原样照搬」** —— 因为目标态（9 个域）现状只覆盖了「雏形」的部分。

---

## 1. 现有资产清单（`ASSET-*`）

| 编号 | 资产 | 现在干嘛 | 行数 |
|---|---|---|---:|
| `ASSET-1` | `memory.py`（`MemoryExtractor`） | `expand_query`；`extract_from_history` | 292 |
| `ASSET-2` | `memory_select.py` | 召回 → 三道闸门 → 装填 | 239 |
| `ASSET-3` | `confidence.py` | 置信度结构规则（来源基数/hits/时效） | 168 |
| `ASSET-4` | `lessons.py` | `has_correction_signal` / `generate_lesson` / 解析 | 185 |
| `ASSET-5` | `session_store.py`（记忆相关部分） | `memories` / `lessons` 两表 + `search` | 1613（整） |
| `ASSET-6` | `text_tokenize.py` | jieba 分词（中文）/ 英文原样 | 197 |
| `ASSET-7` | `core._inject_memories` | 召回+注入（memory + history 兜底） | core.py:1723 |
| `ASSET-8` | `core._inject_lessons` | 注入教训 | core.py:1917 |
| `ASSET-9` | `core._retrieve_history_evidence` | 历史兜底检索（**有范围 bug**） | core.py:2123 |
| `ASSET-10` | `core._learn_from_correction` | 纠正 → 生成教训 | core.py:1973 |
| `ASSET-11` | `core._extract_memories` | 对话结束 → 抽取 | core.py:2154 |
| `ASSET-12` | `memories` 表 | 57 条（`fact/category/confidence/source…`） | — |
| `ASSET-13` | `lessons` 表 | 18 条（**有 `status` 列** + confirm/retire/restore） | — |
| `ASSET-14` | `messages` 表 + FTS | 1582 条（对话原文） | — |
| `ASSET-15` | 相关测试（6 个文件） | `test_memory` 17 / `test_memory_select` 20 / `test_memory_fact_length` 10 / `test_memory_source` 13 / `test_lessons` 24 / `test_lesson_curation` 22 | — |
| `ASSET-16` | 现存的 57 条记忆 / 18 条教训**数据** | 真实数据（`session.db`）—— 就是 ASSET-12/13 两表里的**内容** | — |

---

## 2. 每件资产的处置（`DECISION-*`）

**三个选项**：**复用（KEEP）** / **改造（ADAPT）** / **废弃（DROP）**。
**每件给「为什么」+ 对应到 A2 的哪个组件**。

| 处置 | 资产 | 决定 | 往哪个组件 | 为什么 |
|---|---|---|---|---|
| `DECISION-1` | `ASSET-1` `memory.py` | **ADAPT** | COMP-2 Extract | 抽取逻辑要留，但**产出太粗**（只有 fact 字符串，无语义类型/条件/证据）；要改成产出 A1.3 的对象 |
| `DECISION-2` | `ASSET-2` `memory_select.py` | **ADAPT** | COMP-7 Retrieve | 三道闸门（相关性/置信/近似重复）**可用**；但要加「状态区分」「证据」「预算」 |
| `DECISION-3` | `ASSET-3` `confidence.py` | **KEEP** | COMP-5 State | 结构规则（按来源/命中/时效算分）**与「版本化」正交**，可留；它是「怎么算分」不是「状态」 |
| `DECISION-4` | `ASSET-4` `lessons.py` | **ADAPT** | **COMP-2 Extract**（主）| 教训（= 一种记忆）要并入 A1.3 的对象模型（它的 `applies_when` 是「条件」的雏形）；生成/解析属 Extract；它的**状态**那半归 COMP-5 |
| `DECISION-5` | `ASSET-5` `session_store.py` | **KEEP 基底** | COMP-0 Store | SQLite + FTS 基建**可用**（加表：evidence/entity/version…） |
| `DECISION-6` | `ASSET-6` `text_tokenize.py` | **KEEP** | 检索侧 | jieba 分词照用 |
| `DECISION-7` | `ASSET-7` `core._inject_memories` | **DROP**（拆出去） | → COMP-7 Retrieve（召回）| **违反 A1.5 IF-2-C7**：现在「召回+注入」写在一个函数里 → 必须拆开（召回归 Retrieve，注入归 Context Assembler） |
| `DECISION-8` | `ASSET-8` `core._inject_lessons` | **DROP**（同上） | → 同 | 同上：注入归 Context Assembler |
| `DECISION-9` | `ASSET-9` `core._retrieve_history_evidence` | **ADAPT + 修范围** | COMP-7 Retrieve | **有 bug**（搜到了已发内容）→ 要加 `seq <= len(history)` 过滤；且**归到「检索」而不是「注入」** |
| `DECISION-10` | `ASSET-10` `core._learn_from_correction` | **KEEP** | **COMP-2 Extract**（主）| 纠正信号→教训的钩子可留（触发 → 生成教训 = 提取） |
| `DECISION-11` | `ASSET-11` `core._extract_memories` | **KEEP（改造）** | COMP-2 Extract | 触发点可留；要改产出对象 |
| `DECISION-12` | `ASSET-12` `memories` 表（57 条） | **ADAPT（加列/加表）** | COMP-0 Store | 现有列（fact/category/confidence/source）保留；要加 evidence/state/version 等 |
| `DECISION-13` | `ASSET-13` `lessons` 表 + status | **KEEP（借鉴）** | **COMP-0 Store**（主）| **是「状态治理」的现成先例**（status + confirm/retire/restore）→ 可借鉴到 A1.3 的 OBJ-5；表归 Store、**状态模式归 COMP-5** |
| `DECISION-14` | `ASSET-14` `messages` 表 + FTS | **KEEP** | COMP-0 Store | 对话原文是**历史兜底**的数据源 |
| `DECISION-15` | `ASSET-15` 6 个测试文件 | **ADAPT** | — | 大部分可留，但断言要按新对象模型改 |
| `DECISION-16` | `ASSET-16` 57 条记忆/18 条教训数据 | **KEEP** | — | 真实数据，别丢（现网用户数据） |

---

## 3. 「不能原样照搬」的硬理由（3 条）

| 理由 | 对应 |
|---|---|
| **「注入」和「召回」必须拆开**（现在是 `_inject_memories` 一个函数） | A1.5 IF-2-C7 / A2 §4 |
| **现有产出太粗**（一条记忆只有 `fact` 字符串 + `category` + `confidence` + `source`） | A1.3 OBJ-3（要语义类型 / 条件 / 证据） |
| **现状没有「证据」「版本」「实体」「状态」「认知事件」** | A1.3（6 个 OBJ 是全新的） |

---

## 4. 迁移步骤（`MIG-*`）—— 建议顺序

| 编号 | 状态 | 步骤 | 做什么 | 怎么算完 |
|---|---|---|---|---|
| `MIG-1` | ✅ 已完成 | **先修 bug**（独立、3 行） | `_retrieve_history_evidence` 加 `seq <= len(history)` 过滤 | `A1.6-TC-N7` ④（不重复返回已提供的内容） |
| `MIG-2` | ✅ 已完成 | **拆「注入」与「召回」** | `_inject_memories` 拆成：`recall_memories`（召回/选）↔ `_inject_memories`（注入） | `A1.5-IF2-5` / `A1.5-IF2-6`（约束 `IF-2-C7` 的验收） |
| `MIG-3` | ✅ 已完成 | **加对象**（A1.3） | 加 `evidence` / `entity` / `version` / `state` 这些对象（表） | A1.3 的 OBJ 存在 |
| `MIG-4` | ✅ 已完成 | **改造抽取产出** | `extract_from_history` 产出 A1.3 的 Memory（含语义类型/条件/证据） | `A1.6-TC-N1` |
| `MIG-4.5` | ✅ 已完成 | **门面**（解耦方案） | 新建 `memory_subsystem.py`：`MemorySubsystem` + `MemoryQuery`（retrieve / ingest）；core 的 `recall_memories` / `_retrieve_history_evidence` 改为薄适配 | `A1.5-IF2-5` / `A1.5-IF2-6` |
| `MIG-5` | ⬜ 待做 | **改造检索** | `memory_select` → 加状态区分 / 证据 / 预算 | `A1.6-TC-N7` |
| `MIG-6` | ⬜ 待做 | **治理** | `delete` → 降级/归档/遗忘三分 + 审计 | `A1.6-TC-G1` |
| `MIG-7` | ⬜ 待做 | **主动认知** | 新增 `Proactive` 组件（后台→CognitiveEvent） | `A1.6-TC-N8` |
| `MIG-8` | ⬜ 待做 | **与 Task Runtime 交互** | 新增（现在没 Task Runtime） | `A1.4-FLOW9-1..3` |

**验收**：
- `A3-MIG-1` 每步都有「怎么算完」（对应到 A1.6 的 TC 或 A1.x 的验收）
- `A3-MIG-2` 顺序**不违反依赖**（先修 bug / 拆→再加对象→再改造）

**进度（2026-12-17）**：**MIG-1 ✅ / MIG-2 ✅ / MIG-3 ✅ / MIG-4 ✅ / MIG-4.5 ✅**（代码 + 测试 + 变异测试已做）。下一个：**MIG-4.6 / 4.7（core 薄适配 + 守卫）**，然后 **MIG-5**。

---

## 5. 不动的 / 不归这次的

| 东西 | 为什么 |
|---|---|
| `memories` / `lessons` / `messages` 现有数据 | **保留**（用户数据） |
| `confidence.py` 的结构规则 | 保留（正交） |
| **存储选型**（SQLite / 向量 / 图） | A2 已留白 → 「A2.5 / 实现前」 |
| 其它模块（工具/压缩/上下文装配） | 不在 A3（A3 是**记忆**这块） |

---

## 6. 待 A4

| 事 | 阶段 |
|---|---|
| SRS + 可执行验收标准 | **A4** |
| 每件资产的具体改法（代码级） | 实现期（A4 之后） |
| 存储选型 | A2.5 |

---

## 7. 出典

- `现状代码资产盘点_vs_目标态.md`（本 A3 的**现状依据**）
- `Memory_Subsystem_设计基线_V0.1.md` §9（A3 定位）
- `Memory_Subsystem_总体架构设计_V0.1.md`（A2：组件 COMP-*）
- `Memory_Subsystem_核心数据对象概念模型_V0.1.md`（A1.3：OBJ-*）
- `Memory_Subsystem_核心业务流程_V0.1.md`（A1.4：FLOW-*）
- `Memory_Subsystem_职责边界与接口约束_V0.1.md`（A1.5：BOUND-*/IF-*）
- `Memory_Subsystem_业务验收用例_V0.1.md`（A1.6：TC-*）
