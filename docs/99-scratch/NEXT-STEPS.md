# 下一步做什么 —— 唯一待办入口（2026-12-14 整理）

> **这份文档是"接下来要做什么"的唯一入口。**
> 原来这件事分散在 6 份文档里（`next-steps-2026-12-08` / `quality-review-2026-12-12` /
> `pending-designs-2026-12-12` / `work-plan-2026-12-13` / `product-direction-v2-2026-12-13` /
> `architecture-review`），读一遍要翻 6 份、还要自己做交叉比对。现在**只在这里看待办**。
>
> **旧文档不删**——它们是"为什么这么排"的依据（证据、勘误、被推翻的方案都在原文里）。
> 本文每一行都标了出典，要细节就跳过去。

---

## 0. 现在是什么状态

```
测试      1243 passed / 1 xfailed（并行 -n 8 ~42s）
代码      ~14,667 行（顶层 + tools，不含测试）
提交      259 个   (git log 为准 —— 不写哈希:这份文档自己也是提交)
core.py   2585 行（architecture-review 自己的预警线 1500，超 72%）
garage/   48 MB（12-14 从 1.4 GB 瘦身）
记忆库    37 条（清理后）
```

---

## 1. 该做的（未完成）

按「收益/风险」排序。每项都带**为什么**和**出典**。

### 1.1 拆 `core.py`（3~5 天，风险最高）

**为什么**：`architecture-review.md` 自己定的预警线是「> 1500 行 → 再考虑拆」，
现在 **2585 行**（超 72%），条件早已成立。下批计划（Cron / Gateway / Sub-agent）也要往这里挂。

**方案**（`quality-review` §2.2）：
```
injections.py   六段注入与缓存顺序
interrupt.py    监听器 + 检查点 + InputSource
learning.py     纠正/错误反思钩子
runtime.py      锁 / 用量 / 落库 / 日志
core.py         只留循环与编排，目标 800 行以内
```

**风险与做法**：先只拆 `injections.py`（改动面最小、被 `test_skills.py` 等覆盖最好），
验证一轮再决定要不要继续。

**状态**：⏸ **按作者要求往后放（12-14 晚）** —— 不是不做。

**⚠️ 不要因为这一条被推迟就把整张表停住**：§1.2 / §1.5 / §1.7 与 §3 的
Zone 4 / 输入层 v2 都写了「依赖 core 拆分」—— 那是**原 work-plan 的排序**，
不是当前状态。真正不依赖它、可以现在就做的：

| 可先做 | 为什么不受影响 |
|---|---|
| §1.4 POSIX 打断（`input_source.py` 加 termios/select） | 只动 `input_source.py`，与 core 无关 |
| §1.6 的六条小项 | 各自在自己模块里（`screenshot.py` / 临时产物 / 压缩器） |
| §1.2 工具结果结构化 | 改的是 `tools.registry` 的返回值契约 —— 拆 core 反而会让接口更容易变，现在做也行（但面大） |

**建议**：要么现在做上面这几条，要么等 §1.1 排上 —— 二选一，别让整张表悬着。

---

### 1.2 工具结果结构化（中，`pending-designs` #1）

**为什么**：`is_tool_error` 至今仍是**字符串判定**（前缀匹配 `[ToolDispatch]`/`[错误]`）。
结构化返回值（`ToolResult` 对象）能让"成功/失败"不再靠猜字符串。

**当前核实**：`ToolResult` 零命中，`is_tool_error` 4 处消费方。
**文档**：`90-research/tool-result-structuring-design.md`

---

### 1.3 确认意图说明 + 会话摘要（中，`pending-designs` #2）

**为什么**：确认框只显示"要写文件"，不说明**为什么写**；会话也没有主题摘要。
**当前核实**：无 `intent` 参数、无三列 schema。
**文档**：`07-phase4-proactive/ux-intent-and-session-summary-design.md`

---

### 1.4 POSIX 打断补全（中，`pending-designs` #8）

**为什么**：`input_source.py` 里没有 `termios`/`select` —— **Linux/macOS 上 `/p` 打断失效**。
**文档**：`05-cross-platform/prompt-toolkit-migration-plan.md` 第 3 步

---

### 1.5 四区 Context Assembler（大，`pending-designs` #12）

**为什么**：现在是全局静态前缀（Prompt Cache 友好），但"每轮选哪些历史/记忆"没有独立装配层。
**文档**：`90-research/system1-and-context-assembly-eval.md` §2.3

---

### 1.6 其它小项（各自 0.5~1 天）

| 项 | 为什么 | 出典 |
|---|---|---|
| `screenshot` 工具 | `read_image` 已做，`screenshot` 仍是占位（未注册） | `pending-designs` #4 |
| 临时产物「询问清除」 | 现在只报告"garage 新增 N 项"，没升级成"一键清除" | `pending-designs` #7 |
| 压缩器「每 5 次重建摘要」 | 无重建计数，长期压缩会漂 | `pending-designs` #10 |
| 检查项沉淀（check 库） | 文档自己写「等跑出真实条目再建」 | `pending-designs` #11 |
| `.exe` 打包 / 自动更新 | 先有稳定交付流再说 | `pending-designs` #13 |
| 输入层常驻 Application 第 3-5 步 | 第 1、2 步已做 | `pending-designs` #3 |

---

### 1.7 旁路调用优化（`quality-review` §3 第一优先，2~3 天）

**为什么**：`expand_query` 每个用户回合调一次（**不是每个工具轮** —— 它在
`chat()` 开头的 `_inject_memories()` 里，且记忆库为空时整段跳过）；
记忆抽取也在返回路径上。
**方案**：①记忆抽取移出返回路径 ②`expand_query` 改成"先本地 jieba 检索，零命中才调模型"。
**风险**：动的是主循环时序，需要仔细测。**建议等 1.1 拆完后再做**（`expand_query` 在 `core.py` 里）。

---

### 1.8 打断语义阶段三：`_effect` / `_batch` 结构化字段（小，`pending-designs` #5 剩余）

**为什么**：阶段二（批次上下文 N/M）已完成，但 `turn_context.RunRecord` 仍是字符串摘要
（`tool / summary / outcome / report` 四个字段），没有结构化的 `_effect` / `_batch`。
`strip_meta` 也没为它改过 —— 结构化字段是给「下游消费方」用的（现在没有消费方，
所以暂时看不出缺）。

**出典**：`pending-designs-2026-12-12.md` §一·3（阶段三）、
`04-hardening/interrupt-semantics-plan.md` §8。

**规模**：小。**注意**：阶段二时低估过一次 —— 「加两个字段」实际还要改
`note_tool_result()` 的调用时机（被打断/未开始的调用压根不进 `runs`）。

---

---

### 1.9 ✅ 已做（12-15，`894820a`） 输出截断：把 `last_truncated` 分支接上 `save_partial`

**为什么**：`finish_reason ∈ {length, max_tokens}` 的拦截走 `core.py:909` 的独立分支
**直接 `continue`** —— **它从不调 `arg_guard.guard()`，也不调 `save_partial`**。
所以参数被截断时**连残骸都不存**（`grep save_partial core.py` 零命中），
模型只看到「都没有执行」四个字，看不到断在哪。

**与 `arg_guard.guard()` 的对比**：guard 路径（解析走正则兜底 + looks_truncated）
`存 garage/_partials/` 并给断点尾部；`last_truncated` 路径**什么都没有**。
这是 12-13 引入的缺口（当时 streak 修了、证据没修）。

**改法**：在 909 分支里对每条 tool_call 调 `arg_guard.save_partial()`，
把证据落到 `garage/_partials/`，在 `_truncation_block_message` 里加一行「证据在 <路径>」。

**实测依据**：12-03 唯一一次真实截断（write_file，11,733 字符）时，
`arg_guard.guard()` 那次**有**存 `_partials`（模型看到提示后改成分段写、成功）；
若那条走的是 last_truncated 分支，模型就什么都看不到了。

**出典**：`90-research/output-truncation-survey.md`（12-14 调研）+ 12-15 核实。

---

### 1.10 ✅ 已做（12-15） `edit_file` 工具（`output-truncation-survey` §5 P0）

**为什么**：**从源头减重**。`write_file(mode="line")` 要数绝对行号，模型不擅长；
`write_file(overwrite)` 整文件重写又容易撞输出上限（12-03 那条 11,733 字符就是它）。
`edit_file(old_str, new_str)` 只传两小段 —— 把「改几行」从「重写整个文件」变成「两个小串」。

**设计要点**（`output-truncation-survey.md` §5 P0）：
· `old_str` 必须在目标文件中**唯一匹配**（不唯一或找不到时如实返回上下文错误，不替模型猜位置）
· 在 `prompt.py` 里写明：改已有文件一律优先 `edit_file`；`write_file(overwrite)` 只用于新建或小文件
· 顺带把 §5 P1（禁止 heredoc 写大文件）并入 —— 不单独立项

**实测依据**：12-03 那个案例里，模型**看到截断提示后自己就改成了分段 append**（成功）——
说明它愿意分段写、也知道该用，只是 `mode="line"` 要数行号它做不到。

**出典**：`90-research/output-truncation-survey.md` §3.1 / §5 P0。

**不做**：`output-truncation-survey.md` §5 的 P3（Schema 参数排布）—— 依据不成立。
12-01 的 14,035 字符 write_file 是 `content` 在前，12-03 被截断那条是 `path` 在前，
**同一模型参数顺序不稳定**；3 个 `_partials` 里 `missing_keys` 全为空（path 没丢过）。

**后续两轮修补（同日，review 抓的）**：`turn_context.changed` / `tool_guardrails.MUTATING_TOOLS`
/ `_inject_cwd` 路径规则漏接 `edit_file`；截断提示与 `prompt.py` 第 7 条不一致（都改了）；
`edit_file` 读文件写死 utf-8 → 复用 `_try_decode`（`write_file` 三个 mode 同款坑一并抽
`_read_existing()`）；`old_string == new_string` 早退回「无变化」；`UnicodeEncodeError`
（GBK 文件 + emoji）报错 + 清 `.hermes-tmp`。

---

---

## 2. 已完成（别重复做）

`pending-designs` 的 16 条里，**7 条已做完**（核实到 12-14 晚）：

| # | 项 | 何时 | 结果 |
|---|---|---|---|
| 5 | 打断阶段二三 | 12-13 | 阶段二（批次上下文 N/M）完成；**阶段三未做 → 见 §1.8** |
| 6 | 批次上下文 + `finish_reason` | 12-13 | `finish_reason ∈ {length, max_tokens}` → 整批不执行 |
| 9 | 两项定向重构 | 12-13~14 | `import shutil` 提顶部；分发表**评估后不做**，改补 26 条契约测试 |
| 14 | `retention` 接 CLI | 12-13 | `/archive` + `/archive apply`（计划→确认→执行三段式） |
| 15 | 存量记忆拆分 | 12-14 | 34 → 23 条（后清理到 37 条），40 个信息点零丢失 |
| 16 | 持久层占位文案 | 12-13 | `MISSING_TOOL_REPLY` → `[结果未知]` |
| 3 | 输入层常驻 App 第 1、2 步 | 12-13 | `ui.raw()` 线程安全完成、`QueueSource` 抽象完成 |
| — | 输出截断 `save_partial` 接上 | 12-15 | `core.py` 截断分支接 `arg_guard.save_partial`，提示里给证据路径 |
| — | `edit_file` 工具 | 12-15 | 按内容定位替换（`old_string` 唯一匹配）；tool 数 6 → 7 |
| — | 代码审查 6 项修复 | 12-15 | 单遍反转义、`write_file` 保留编码/换行/清 `.hermes-tmp`、`InterruptListener` 跨行退格与无 msvcrt 早退、`run_improvement` 多文件全量回滚、`SessionStore._connect()` + WAL（29 处统一收口）、`write_file(content="")`（含 `line` 模式防 `IndexError`） |

**另有两批不在 `pending-designs` 里但已做完**（见 §4）：
- 12-14 晚：P1 收尾（garage 瘦身 / 两段内联逻辑抽取 / 第二轮 review 的两个 bug）
- 12-14 晚：英文标识符 dual（驼峰子词可查）

---

## 3. 明确不做的（别翻出来当待办）

| 项 | 理由 | 出典 |
|---|---|---|
| `main.py` 命令分发表 | 收益小、风险落点差（含 2 条动数据分支且零测试）、成本 0.5h→2-3h | `work-plan` ④ → 评估后改 5b' |
| 工具结果结构化（**原排 core 拆分之后**） | 先拆文件再改返回值契约 —— 但 core 拆分已被推迟，见 §1.1 | `work-plan` §5 |
| 工具并发执行 | 调研结论明确「不推荐现在做」 | `work-plan` §5 |
| 知识图谱记忆 | 自己的调研已否掉 | `work-plan` §5 |
| Cron / Gateway / Sub-agent / Plugin / GUI | 只有目标没有设计，`core.py` 没拆完前没地方挂 | `work-plan` §5 |
| Zone 4 / 输入层 v2 | 大重构；**原 work-plan 的排序**是「core 拆分之后」（现在 core 拆分被推迟 → 见 §1.1 的说明） | `work-plan` §5 |
| 记忆加 `kind` 字段 | **观察项**：如果清理后又攒出十几条「任务进度」型记忆才做 | 12-14 讨论 |

---

## 4. 已完成的活动（12-08 之后，按时间）

> 这一段是「免得重复做」的对照表。详细经过在 `development-history.md`。

| 时间 | 内容 |
|---|---|
| 12-08 | **P0 五项全部收口**（session_store 三 bug / Prompt Cache 顺序 / `/improve` 三 bug / cygpath / 工具超时） |
| 12-09 | **测试提速** 165s → 52s（`-n 8`） |
| 12-10 ~ 12-11 | 文档同步三轮 |
| 12-12 | 修 `quality-review` 三缺陷（`write_file` 前缀误判 / `arg_guard` 误杀 / `Any` 未导入） |
| 12-13 | `pending-designs` 第一批 5 项（`MISSING_TOOL_REPLY` / 批次上下文 / `finish_reason` / `/archive` / 测试盲区复盘） |
| 12-14 | 记忆库清理 34→23；第二轮 review 抓的 2 个 bug（`/archive` 确认前执行、截断升级建议死代码）；P1 收尾（garage 瘦身 / 内联抽取）；英文标识符 dual |
| 12-15 | 输出截断接 `save_partial`；新增 `edit_file` 工具；代码审查 6 项缺陷修复（单遍反转义 / `write_file` 编码与 `.hermes-tmp` 清理 / `InterruptListener` / `run_improvement` 多文件回滚 / `SessionStore._connect()` + WAL / `write_file(content="")`） |

---

## 5. 出典对照（要看细节时跳哪里）

| 想问什么 | 看哪份文档 |
|---|---|
| 这条待办的**完整方案** | `pending-designs-2026-12-12.md`（16 条逐条核实，含勘误） |
| 为什么这么排 | `work-plan-2026-12-13.md`（8 项排期 + 纪律） |
| 历史体检结论 | `next-steps-2026-12-08.md`（P0/P1/P2）· `quality-review-2026-12-12.md` |
| 产品方向 | `product-direction-v2-2026-12-13.md`（"跨域能力"而非"教学助手"） |
| 架构预警线 | `architecture-review.md`（08-21 老文档，有 12-09/12-13 更新标注） |
| 我做的东西到底能干什么 | `现状说明.md`（白话版，只给作者自己看） |
| 已经走过的路 | `docs/00-overview/development-history.md`（全文主线） |
| 输出截断的方案 | `90-research/output-truncation-survey.md`（12-14 调研，§5 四个优先级） |
| 代码审查 6 项修复方案 | `04-hardening/code-review-bugfix-plan-2026-12-15.md`（12-15 含测试方案与变异守门） |

---

## 6. 每项都要遵守的纪律

（来自 `work-plan` §七，原文照录）

1. **改动前先核实** —— 凡是"多久调一次""谁消费它"这类**调用链断言**，必须跑一遍或列出所有调用点。
2. **改完必做变异测试** —— 把修复退回去，看测试挂不挂。
3. **只在 `main` 上做**，每项单独提交，提交信息写清"改前什么行为、改后什么行为"。
4. **改完跑全量**，不能有 fail、不能新增 skip。**测试条数可以跌** ——
   删掉废弃行为的测试时本来就该跌（`verify_stop` 那次就是）。
5. **（12-14 新增）每新增一道"门"（拦截、暂停、驳回、确认），写一行注释：删掉哪行会红哪条测试。**
