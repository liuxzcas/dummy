# 上下文装配现状盘点（2026-12-15）

> **这份文档要说什么**：每轮发给 LLM 的 `messages` 是怎么拼出来的——**谁、在什么时候、
> 往哪里、写什么内容**。给「要不要统一成 Context Assembler」当讨论前提。
>
> 起因：T0.1 标定时发现**历史兜底通道的检索范围**不合理（搜到的是模型已经看过的内容）——
> 根因是**上下文装配没有独立层**：谁都能往 `history` 里写东西，但没人管「该不该进、进多少、给谁看」。
> 对应设计文档 `90-research/system1-and-context-assembly-eval.md` §2.3（**只有 10 行概念，不是设计**）。

---

## 1. 先看全貌：一共 8 个 `llm.chat()` 调用点

| # | 位置 | 谁 | 发给 LLM 什么 | 什么时候 |
|---|---|---|---|---|
| **1** | `core.py:860` | **主对话·工具循环** | `strip_meta(self.history)`（**全量 history**）+ 工具定义 | 每次循环（每轮可能多次） |
| **2** | `core.py:1350` | **预算耗尽收尾** | `strip_meta(self.history)`（**全量 history**） | 用尽 max_tool_turns 后一次 |
| 3 | `memory.py:212` | **expand_query** | `[system=EXPAND_PROMPT, user=问句]` | 每轮 1 次（`_retrieve_history_evidence` 里） |
| 4 | `memory.py:243` | **记忆抽取** | `[system=EXTRACT_PROMPT, user=整段对话（每条截 500 字）]` | `chat()` 返回前，旁路 |
| 5 | `lessons.py:126` | **教训生成** | `[user=prompt]`（含触发文本） | 纠正命中 / 工具错误时，旁路 |
| 6 | `compressor.py:293` | **L2 增量摘要** | `[user=摘要 prompt（旧摘要+新块）]` | `_maybe_compress()` 触发时 |
| 7 | `self_improve.py:120` | **改进提案** | `[user=prompt（错误统计+样本）]` | `/improve` 手动 |
| 8 | `self_improve.py:164` | **生成新文件内容** | `[user=prompt（原文件全文）]` | `/improve` 手动 |

**主对话（#1/#2）发的是「全量 history」** —— 这句是这份盘点最重要的一句话。
其余 6 个都是**旁路**（不是主对话的上下文链）。

---

## 2. `self.history` 里到底装了什么（#1/#2 发出去的）

`self.history` 是一个 openai 风格的 messages 列表，**第 0 条是 system**，后面是对话。

### 2.1 第 0 条 system = `prompt.build_system_prompt()` + **6 段注入**

基础 system 由 `prompt.py:build_system_prompt(tool_names)` 生成（工具列表 + 使用规则，约 2.1K 字符）。
然后每轮 `_chat_impl` 开头按顺序调 6 个 `_inject_*`，**全部往 `history[0]["content"]` 里写**：

| 顺序 | 调用（`_chat_impl` 794-799） | 段 marker | 内容 | 预算/上限 | 谁提供数据 |
|---|---|---|---|---|---|
| 1 | `_inject_cwd()` | `当前工作目录:` | cwd + 路径规则 | — | `os.getcwd()` |
| 2 | `_inject_workspace()` | `## 工作区约定` | garage 约定 + 清理引导 | — | `workspace.ensure()` |
| 3 | `_inject_skills()` | `## 可用技能` | 技能索引（名+描述） | `MAX_SKILLS=15` 条 | `skills_manager.build_skills_index()` |
| 4 | `_inject_memories(user_input)` | `已知事实(记忆):` + `相关历史记录:` | 记忆 + 历史片段 | **400 + 200 字符** | `session_store.search(source=memory/message)` |
| 5 | `_inject_lessons(user_input)` | `已知教训(规则):` | 教训 ≤5 条 | `picked[:5]` | `session_store.search(source=lesson)` + 保底 |
| 6 | `_inject_datetime()` | `今天是:` | 日期（只到天） | — | `datetime.now()` |

**顺序不是随便写**：注释说「**静态在前、动态在后**」（prompt cache 前缀匹配，改一个字节后面全废 — 30 倍价差）。
这个顺序是**靠注释+约定**保持的，没有机制。

### 2.2 几个关键细节

| 事 | 在哪 |
|---|---|
| 写入机制 | `_inject_section(marker, block)`（`core.py:1665`）— 按 `\n\n` 划段、**幂等替换**（不是追加） |
| 每轮先剥旧的 | `_strip_memory_block()`（`core.py:1706`）剥 `已知事实(记忆):` + `相关历史记录:` 两段 |
| 注入发生在 | `_append_user_turn` **之前**（`796-799` vs `829`）— 所以调用时 `self.history` = 上一轮结束的 history |
| 压缩会改 history | `_maybe_compress()`（`core.py:1572`）每轮 LLM 调用前；L1 折叠 tool 结果 / L2 摘要前缀 → `self.history = result.history` |

### 2.3 `_inject_memories` 里其实有两条通道（都要看）

```
_inject_memories(user_input)                       core.py:1723
  ├─ 主通道: list_memories() → memory_select.select() → ≤400 字     （记忆库 memories）
  └─ 兜底:   _retrieve_history_evidence(user_input) → ≤200 字      （messages 表，全库搜索）
                └─ expand_query(user_input)  ← 每轮一次 LLM 调用（#3）
                └─ session_store.search(term, source="message", limit=2)
```

**⚠️ 这个兜底通道的检索范围是「全库」**（`search` 不按 session 过滤）→
**会搜到当前 `self.history` 里已有的内容**（实测：约 35% 命中是本会话已见过的，见 §5）。

---

## 3. 旁路的 6 个调用（#3~#8）——各自拼，没统一入口

| 调用 | 输入从哪来 | 大小控制 | 与主对话的关系 |
|---|---|---|---|
| #3 expand_query | user 问句 + `EXPAND_PROMPT` | 问题原样 | 在主循环**前**（`_retrieve_history_evidence` 里）同步调 |
| #4 记忆抽取 | **整段对话**：`每 role∈{user,assistant} 的消息 content[:500]` 拼起来（`memory.py:238`） | **每条截 500 字，全发** | `chat()` 返回前，旁路 |
| #5 教训生成 | 触发文本（纠正/工具错误）200 字 | 200 字 | 事件驱动，旁路 |
| #6 L2 摘要 | 旧摘要 + 待折叠块 | `summary_max_tokens` | `_maybe_compress` 里，同步 |
| #7 改进提案 | 工具错误统计 + 近期样本 | 样本截断 | `/improve` 手动 |
| #8 生成文件 | 原文件全文 | 无 | `/improve` 手动 |

**共同点**：都是 `messages=[{...}]` **临时拼**的 —— 没有统一的「挑哪些片段」的层（Zone 4 说的就是这个）。

---

## 4. 对照四区设计（`system1-and-context-assembly-eval.md` §2.3）

| 区 | 设计说 | 现状 |
|---|---|---|
| **Zone 1** 静态前缀（基础 system+工具+技能） | 进程内恒定 | ⚠️ 部分：base system + 技能索引都在 `history[0]`，但**和动态段混在一段**里（靠位置和 `_inject_section` 的 marker 分开） |
| **Zone 2** 固化历史（只追加） | 只在 L1/L2 时重写 | ✅ 就是 `history[1:]` |
| **Zone 3** 可替换（记忆/教训/日期） | **在 Zone 2 之后** | ❌ **还在 `history[0]`（system）里**——设计说它要在历史之后 |
| **Zone 4** 旁路独立拼接 | 按任务挑最小片段 | ❌ 没做（6 个旁路各自拼，见 §3） |

**一句话**：现在的形态是「**所有可替换的东西都塞进 system prompt 的第 0 条**」，
而设计要的是「Zone 3 挪到历史之后 / Zone 4 独立」。

---

## 5. 这个盘点引出的一个具体 bug（已量化）

**历史兜底通道搜到了「模型已经看过的内容」**：

- `session_store.search()` 只按 `source` 过滤，**不按 session 过滤**（`session_store.py:1046`）
- 而 `self.history` = 当前会话、且 `save_history` 的 `seq` = `enumerate(history,1)`（`seq ≤ len(self.history)` 就在 context 里）
- 所以**同会话 + seq ≤ len(self.history) 的命中 = 已经发给模型了**

**实测**（36 条真实 user 消息）：
- 过滤前 142 个命中 → 过滤掉「同会话且已在 history」后剩 84 个（**-40.8%**）
- **过滤后剩下的 100% 都是跨会话**（不是本会话能看到的）

**修法（待定）**：在 `_retrieve_history_evidence` 里跳过
`h["session_id"] == self.current_session_id and h["seq"] <= len(self.history)` 命中（约 3 行）。

---

## 6. 这份盘点的结论

1. **主对话的上下文 = `history[0]`(system+6段注入) + `history[1:]`(对话)**，全量发
2. **6 个注入段都冲进 system** —— 包括设计里说该放在「历史之后」的记忆/教训/日期
3. **旁路 6 个调用各自拼 messages**，没有统一入口（Zone 4 空缺）
4. **没有「装配层」**：顺序靠注释、预算各自定、**范围各自定** → 所以历史兜底的范围 bug 才会漏

**要统一管理（Context Assembler），得先有设计**：上面 §1-§4 是现状，
下一步是决定「要把什么收进一层、怎么收」（轻：一个类收 6 个 `_inject_*`；
重：四区 + Zone 4 按任务拼接）。

---

## 7. 出典

- `core.py:794-799`（6 个注入的调用顺序）
- `core.py:1665` `_inject_section` / `core.py:1706` `_strip_memory_block`
- `core.py:1723` `_inject_memories` / `core.py:2123` `_retrieve_history_evidence`
- `core.py:860`、`:1350`（主对话 / 收尾的 `llm.chat`）
- `memory.py:212`、`:243`、`lessons.py:126`、`compressor.py:293`、`self_improve.py:120`、`:164`（6 个旁路）
- `session_store.py:1046`（`search` 不按 session 过滤）、`session_store.py:672-714`（`save_history` 的 seq）
- `prompt.py:229` `build_system_prompt`
- `docs/90-research/system1-and-context-assembly-eval.md` §2.3（四区设计，105 行的备忘）
- `docs/99-scratch/pending-designs-2026-12-12.md` #9（四区 Context Assembler 条目）
