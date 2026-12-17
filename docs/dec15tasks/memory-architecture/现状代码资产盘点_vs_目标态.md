# GPT 目标态 ↔ 现状代码：差距盘点（2026-12-16）

> **这份文档是什么**：把 GPT 写的两份目标态文档（`Memory_Subsystem_设计基线_V0.1.md`、
> `Memory_Subsystem_核心职责与能力分解_V0.1.md`）**逐能力域**对照现有代码，
> 列出「已有什么 / 缺什么 / 能不能复用」。
>
> **为什么先做这个**：`设计基线 §9` 的顺序里 A1.3「核心数据对象概念模型」是下一步。
> 但不先摸清现有资产，A1.3 的概念对象容易跟代码脱节。
>
> **注意**：GPT 那两份是**目标态**（没看过代码）。本文是**现状**。

---

## 0. 现状资产总览（现有记忆相关代码）

| 文件 | 行数 | 干什么 |
|---|---:|---|
| `memory.py` | 292 | `MemoryExtractor`：`expand_query`（问句→检索词）、`extract_from_history`（对话→facts） |
| `memory_select.py` | 239 | `Candidate`/`Selection` + `select()`：召回 → 三道闸门 → 装填 |
| `confidence.py` | 168 | 置信度**结构规则**：按 source 基数 + hits/时效修正（不信模型自评） |
| `lessons.py` | 185 | `has_correction_signal`、生成教训、`_parse_lessons_response` |
| `session_store.py` | 1613 | SQLite：`memories` / `lessons` / `messages` 三张表 + FTS |
| `text_tokenize.py` | 197 | jieba 分词（中文）/ 英文原样 + 驼峰拆分 |

**数据**（当前 `session.db`）：`memories` 57 条、`lessons` 18 条、`messages` 1582 条。

### 现有两条表的字段

```
memories : id, session_id, fact, category, confidence, created_at, updated_at, hits, source
lessons  : id, session_id, lesson, category, status, created_at, updated_at, hits, applies_when
```

- `memories.source` ∈ {`user_said`(20), `model_inferred`(23), `unknown`(14)} —— **来源分类，不是「推断态」**
- `memories.category` ∈ {项目 25, 技术 15, 偏好 11, general 6}
- `lessons.status` ∈ {`verified`(18)} —— 有 `confirm_lesson` / `retire_lesson` / `restore_lesson`

---

## 1. 逐能力域对照（GPT 的 9 个域 vs 现状）

### 域一：记忆接入与事件接收

| GPT 要求 | 现状 | 结论 |
|---|---|---|
| 接收不同来源信息及其来源元数据 | ✅ 有 `source`（但只有 3 类枚举值） | **部分** |
| 识别「新信息 / 补充 / 更正」 | ⚠️ 抽取时 `replace_id` 表示覆盖 | **弱** |
| 保留输入与原始来源的关联 | ❌ 无（只有 `session_id`） | **缺** |
| 无法读取/来源不明的标记 | ⚠️ `unknown` 算 | 部分 |
| 来源：对话 / 文件 / 工具结果 / 外部数据源 | ❌ **只接对话**（`extract_from_history` 读 history） | **缺** |

**结论**：现状只有「从对话里抽」这一条路。**「事件」这个概念现在完全没有**。

### 域二：记忆提取与原子化

| GPT 要求 | 现状 |
|---|---|
| 从原始信息识别知识主张 | ✅ `memory.py:extract_from_history`（LLM `EXTRACT_PROMPT`） |
| 拆成原子记忆 | ⚠️ LLM 提示词要求「同类合并」→ 产出一条条 fact；`MAX_FACT_CHARS=120` 截断 |
| 保留否定/条件/范围/时间/模态 | ⚠️ 只靠提示词，**没有结构性字段** |
| 区分语义类型（事实/意图/计划/偏好/承诺/观点/推测） | ❌ 只有 `category`（4 类：项目/技术/偏好/general，是主题不是语义类型） |
| 不确定表达不升级为事实 | ⚠️ 无结构化处理 |
| 关联原始事件/证据 | ❌ 无 |

**结论**：**「提取」有，但产出太粗**——只有 `fact` 一个字符串 + `category` + `confidence` + `source`。

### 域三：证据与来源管理

| GPT 要求 | 现状 |
|---|---|
| 记录来源类型、来源标识、时间 | ⚠️ 只有 `source` 枚举 + `created_at` |
| 记忆 ↔ 一个或多个证据 | ❌ **无** |
| 直接证据 / 间接证据 / 推断依据 | ❌ **无** |
| 更新时保留历史依据 | ❌ 无 |
| 从记忆追溯到原始证据 | ❌ **无**（只有 `message` 的 `session_id` 粗关联） |
| 来源失效标记 | ❌ 无 |

**结论**：**几乎为零** —— 这是「证据」整套是新的。

### 域四：实体识别与关系维护

| GPT 要求 | 现状 |
|---|---|
| 识别实体 | ❌ 无 |
| 实体稳定标识 + 别名 | ❌ 无 |
| 实体间关系（有来源/时间/适用） | ❌ 无 |
| 实体扩展检索 | ❌ 无 |

**结论**：**完全没有**。现有的「关系」只有 `category`/`session_id` 这种普通列。

### 域五：状态认知与版本管理

| GPT 要求 | 现状 |
|---|---|
| Confirmed / Inferred 双层 | ❌ **无**（`source=model_inferred` 是「谁说的」，不是「推断态」） |
| 版本 + 不静默覆盖 | ❌ **无**（`add_memory` 带 `replace_id` 时**直接覆盖**旧条目） |
| 记录时间 vs 生效时间 | ❌ 只有 `created_at`/`updated_at` |
| 有效/历史/失效/待确认 状态 | ❌ 无（`memories` 表**无 status 列**；`lessons` 有） |
| 历史版本可追溯 | ❌ 无 |

**结论**：**这是「版本化」整套都是新的**。
（注意：`lessons` 表有 `status`（`verified` 等）+ confirm/retire/restore —— **这个模式可借鉴**）

### 域六：推断、冲突识别与认知修正

| GPT 要求 | 现状 |
|---|---|
| 多证据形成 Inferred State | ❌ 无 |
| 新证据与既有记忆矛盾检测 | ❌ 无（`add_memory` 的 `replace_id` 只是「覆盖」，不是「检测冲突」） |
| 推断依据/置信/范围 | ⚠️ 只有 `confidence`（结构规则算的） |
| 确认建议（重要变化时） | ❌ 无 |

**结论**：**无**（`confidence.py` 是「单条记忆的置信度」，不是「推断」）。

### 域七：记忆生命周期与容量治理

| GPT 要求 | 现状 |
|---|---|
| 区分降级 / 归档 / 遗忘 | ❌ **只有 delete**（`delete_memory` / `delete_lesson`） |
| P0~P3 分级 | ❌ 无 |
| 识别重复/低价值/临时/过时 | ⚠️ `memory_select` 有「近似重复」闸门（只用于选，不用于删） |
| 删除时处理关联（关系/推断） | ❌ 无（无关系） |
| 恢复/重新激活 | ❌ 无（lesson 有 restore） |
| 治理动作可审计 | ❌ 无 |

**结论**：**无**（except delete）。

### 域八：记忆检索与证据提供

| GPT 要求 | 现状 |
|---|---|
| 理解检索请求（主题/实体/时间/类型） | ⚠️ 只用 FTS（`search()`）+ `memory_select.select()` |
| 检索相关记忆 | ✅ 有（FTS source=memory） |
| 实体关系扩展 | ❌ 无（无实体） |
| 区分当前/历史/推测 | ❌ 无 |
| 返回证据/来源/不确定性 | ⚠️ 只有 `source` 标签 + `confidence` |
| 结果不足/冲突明确报告 | ❌ 无 |
| 按检索预算 | ✅ `MEMORY_BLOCK_BUDGET=400`（但这是注入预算，不是检索结果预算） |

**结论**：**基础检索有**（FTS + 闸门 + 装填），**没有** 实体扩展 / 状态区分 / 证据返回。

### 域九：主动认知与事件发布

| GPT 要求 | 现状 |
|---|---|
| 后台运行 | ❌ 无（一切在对话轮里同步发生） |
| 发现新事实/变化/关系 | ❌ 无 |
| 冲突/不确定性识别 | ❌ 无 |
| 形成认知事件/建议 → 交 Agent Runtime | ❌ 无 |
| 事件去重/追踪 | ❌ 无 |

**结论**：**完全没有**。A→B→C 路线里，现在连 **A 阶段** 都只是「对话轮驱动」的雏形。

---

## 2. 汇总表：9 个域的状态

| 能力域 | 现状 | 说明 |
|---|---|---|
| 1 接入与事件接收 | 🟡 **部分** | 只有「从对话抽」一条路；无事件概念 |
| 2 提取与原子化 | 🟡 **部分** | 有 LLM 抽取；但只有 fact 字符串，无语义类型/条件字段 |
| 3 证据与来源 | 🔴 **几乎为零** | 只有 source 枚举 |
| 4 实体与关系 | 🔴 **无** | 完全没有 |
| 5 状态认知与版本 | 🔴 **无** | 无 Confirmed/Inferred、无版本（`lessons` 的 status 模式可借鉴） |
| 6 推断/冲突/修正 | 🔴 **无** | 只有单条 confidence |
| 7 生命周期与治理 | 🔴 **几乎无** | 只有 delete |
| 8 检索与证据提供 | 🟡 **基础有** | FTS + 闸门 + 装填；无实体扩展/状态区分 |
| 9 主动认知 | 🔴 **无** | 无后台、无事件 |

**一句话**：**现状 ≈ 「域 2 的一部分 + 域 8 的基础 + 一点域 1」** ——
**其余 6 个域（3、4、5、6、7、9）基本是空白**。

---

## 3. 现有资产中「可复用」的东西

| 资产 | 能复用什么 |
|---|---|
| `session_store.py` 的 SQLite + FTS 基建 | 表结构可扩（加 evidence / entity / versions 表） |
| `memory_select.py` 的三道闸门（相关性/置信/近似重复） | 可以留作「检索排序」的一部分 |
| `confidence.py` 的结构规则（来源基数 + hits + 时效） | **可以留**——它是「如何算分」的，与「是否版本化」正交 |
| `lessons` 表的 status + confirm/retire/restore | **是「状态治理」的现成先例**（虽然 lessons 只有单一 status） |
| `text_tokenize.py`（jieba + 英文） | 检索侧照用 |
| `MemoryExtractor.extract_from_history` | 抽取入口；**但产出要扩（语义类型/条件/证据）** |

---

## 4. 对 A1.3（核心数据对象概念模型）的启示

**现状里完全没有的概念**（A1.3 要新造）：
1. **Event**（事件）——只在 `messages` 表里隐含
2. **Evidence**（证据）——不存在
3. **Entity / Relationship**（实体与关系）——不存在
4. **State / Version**（确认态/推断态/版本）——不存在
5. **P0~P3 分级**——不存在
6. **认知事件（cognitive event）**——不存在

**现状里有的、A1.3 可以继承的概念**：
- `Memory`（`fact` 字符串）→ 「原子事实」的雏形
- `source` 枚举 → 「来源」的雏形
- `confidence` → 「置信度」的雏形
- `session_id` → 「来源会话」的弱关联

**一句话**：**A1.3 要定义的东西，大部分是「从零造」** —— 现状只提供了 4 个雏形（Memory/source/confidence/session_id）。
