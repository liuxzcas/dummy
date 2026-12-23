# 未实施设计清单（2026-12-12）

> **⚠️ 本文已不是待办入口（2026-12-14 整理）。**
> 要看「接下来做什么」→ 去 [`NEXT-STEPS.md`](./NEXT-STEPS.md)。
> 本文保留作**方案正文**：16 条的完整设计、勘误、逐条核实都在这里。
> 状态：16 条里 7 条已做完（以 NEXT-STEPS §2 为准）。

> **范围**：`docs/` 下所有写了具体方案、但代码里还没落地的内容。
> **方法**：逐份读设计文档 → 按其"改动清单"去源码里逐条 grep / 读文件核实，
> 不采信文档自己的状态标注（有几处标注已经过时，见 §五）。
> 本次核实只读源码，未运行测试。

---

## 勘误（2026-12-13，二轮复核后）

第二轮复核逐条对了代码，确认 4 处要改、1 处结论要收窄、2 条要划掉。

| # | 本文原说法 | 复核结论 |
|---|---|---|
| ① | `main.py:414-643` 是 **13 段** `startswith` | **错**。实测 `user_input.lower()` 分派判断 **15 处**，其中 `.startswith(...)` **10 处**（含 `/mode` 的 `== or startswith` 混合判断），`==`/`in` 判断 **5 处**（`/quit /help /reset /resume /tools`）。"该拆"的结论不变，数字错 |
| ② | #9「记忆抽取是**每轮**三次调用里最贵的那次」 | **错**。`_extract_memories()` 只在 `chat()` 收尾调 **1 次**（`core.py:1165/1181`），不是每个工具轮。12-03 那次 100 个工具轮的会话**只有 1 条用户消息**，实为"主调用 100 次 + 抽取 1 次 + expand_query 1 次"，不是"额外两百次"。Zone 4 值得做的理由要换成「唯一能按任务独立拼接、不污染主前缀的旁路」 |
| ③ | #15「占位被判成功 → 污染错误率统计」 | **结论对、后果说大了**。`is_tool_error(MISSING_TOOL_REPLY) == False` 属实，但**占位文本从不经过它**：4 个调用点（`core.py:932/1805`、`tool_guardrails.py:242`、`registry.py:324`）拿到都是 `dispatch()` 的返回值，而占位是在 `core` 里直接 append 进 history 的。所以今天并没有错误率被污染。真正的问题有两层：一是**给模型的话不够明确**（方案位置 ④ 想要的是"可能已产生副作用"），二是 `NOOP_MARKERS` 的文档语义是"这些前缀 = 非成功"，而这个前缀不匹配 —— 属于**潜在**不一致（将来任何"判历史"的消费方都会读错）。优先级应从"最有价值"下调到"两行、顺手就改" |
| ④ | 排序：`finish_reason` 第 2、批次上下文第 3 | **改**。`finish_reason` 要先定"整批不执行 vs 跳过单条"，不是半天能完；批次上下文只是 `RunRecord` 加字段 + 传递一个批次参数。两者对调。（补充：设计决策其实有先例可循 —— `arg_guard` 的"不执行 + 摆事实"就是这条路，所以没那么重，但确实不该排第 2） |
| ⑤ | `quality-review` 里 `write_file` 前缀误判、`arg_guard` 误杀 | **12-12 已修**，本文不再列为待办。修得比提出的更彻底：`workspace.is_inside_project()` 连"根取 `os.getcwd()`"一起改了，并有专门测试 `tests/test_project_root.py`；`arg_guard.guard()` 增加 `parse_strategy`，只有正则兜底才判截断（`arg_guard.py:226-241`） |

**方法上的反省**：本文开头写明"只读源码，未运行测试"。②和③两处错都出在这儿 —— 它们都是
"某段代码多久调一次"和"某个判定会被谁消费"这类**调用链断言**，读代码容易停在函数体里，
不往上追调用点就会错。凡属这类断言，应该跑一遍或至少把调用点列出来再写。
（③尤其说明问题：它的依据来自 `interrupt-semantics-plan.md` §4.2 步骤 6 的原文，
而那句原文本身就假设了"占位会流经 `is_tool_error`"——**设计文档的论证前提也是错的**，
照抄就会一起错。）

>
> **分类**：
> - **A 类** —— 方案完整、代码零实施
> - **B 类** —— 方案完整、只做了一部分（说清楚哪部分做了）
> - **C 类** —— 有设计但已明确决定不做 / 已被推翻（列出来防止误当待办）
> - **D 类** —— 只有一行目标、没有设计文档（不属于本次范围，末尾列出）

---

## 总表

| # | 文档 | 标题 | 类 | 核实结论 | 规模 |
|---|---|---|---|---|---|
| 1 | `90-research/tool-result-structuring-design.md` | 工具结果结构化 | A | 零实施；`is_tool_error` 仍是字符串判定 | 中 |
| 2 | `07-phase4-proactive/ux-intent-and-session-summary-design.md` | 确认意图说明 + 会话摘要 | A | 零实施；无 `intent` 参数、无三列 schema | 中 |
| 3 | `05-cross-platform/input-architecture-v2-design.md` | 输入层常驻 Application | B | 第 1、2 步做了；第 3-5 步未做 | 大 |
| 4 | `06-multimodal/vision-and-screenshot-design.md` | screenshot 工具 | B | `read_image` 已做；`screenshot` 仍是占位 | 中 |
| 5 | `04-hardening/interrupt-semantics-plan.md` | 打断语义阶段二/三 | A | 正文四步已做；阶段二批次上下文、阶段三结构化字段未做 | 小 |
| 6 | `05-cross-platform/agent-concurrency-interrupt-survey.md` | 批次上下文 / `finish_reason` | A | 两项均零实施 | 小 |
| 7 | `05-cross-platform/temp-artifact-registry-design.md` | 临时产物登记与询问清除 | B | 输入侧已做、autopilot 差集只报告；"询问清除"未做 | 小-中 |
| 8 | `05-cross-platform/prompt-toolkit-migration-plan.md` | 第 3 步 POSIX 打断 | A | 无 `termios`/`select`，Linux 上 `/p` 失效 | 中 |
| 9 | `99-scratch/architecture-review.md` | 两项定向重构 | A | `_inject_section` 已做；另 2 项未做 | 小 |
| 10 | `02-phase2-memory/phase2.2_plan.md` §8 | 每 5 次重建摘要 | A | 压缩器无重建计数 | 小 |
| 11 | `07-phase4-proactive/phase4-step1-…-design.md` §7 | 检查项沉淀（check 库） | A | 刻意推迟，无库无代码 | 待定 |
| 12 | `90-research/system1-and-context-assembly-eval.md` §2.3 | 四区 Context Assembler ⛔ **已作废**（12-15） | A | 零实施（评估性质的方案） | 大 |
| 13 | 同上 §3 | `.exe` 打包 / 自动更新 / 反馈回传 | A | 零实施（可行性备忘） | 大 |
| 14 | SRS FR-3.3 | `retention` / `legacy_images` 接 CLI | A | 模块已写完，`main.py` 无引用 | 小 |
| 15 | `phase4-step2-…-design.md` §8.5 | 存量 5 条超长记忆拆分 | A | 代码有 120 字上限，老数据未处理 | 小 |
| 16 | `04-hardening/interrupt-semantics-plan.md` §4.2 步骤 5-6 | 持久层占位文案 | B | 文案未改；`MISSING_TOOL_REPLY` 不在 `NOOP_MARKERS` | 极小 |

---

## 一、A 类：方案完整、代码零实施

### 1. 工具结果结构化（最值得先做）

**文档**：`90-research/tool-result-structuring-design.md`
状态标注：**草案，未实施 / 待评审**，2026-09-16

**设计要点**：工具返回 `ToolResult{content, is_error, error_kind, exit_code}`
（`content` 文本原样保留，不改成 JSON）；`error_kind` 五值
`none / not_executed / empty_result / transient / permanent`；
判定逻辑永不读文本，只读 `is_error`；迁移分两步（先加字段、再逐个切消费方），
切换前先跑新旧判定并行对照。文档还列了 6 处改动清单。

**核实结果**：全库无 `ToolResult` 类。判定仍是 `lessons.is_tool_error()`
的字符串匹配（`lessons.py:53`），消费方 4 处仍在用它：
`tools/registry.py:324`、`core.py:929`、`core.py:1802`、`tool_guardrails.py:242`。
`grep "class ToolResult"` 零结果。

**需要注意的两点**：
- 改动清单第 5 项指向 `verify_stop.py`，那个文件早已删除（09-16 推翻验证门时删的），
  该行已失效；其余 5 项（5 个工具返回类型、registry、core、guardrails、lessons）仍准确。
- 文档里"并行对照"的埋点方案没写具体落点，实施时要先决定日志写哪。

**为什么值得先做**：它同时修掉四个下游——护栏判重、教训生成、错误率统计、
以及"取消的 pytest 被当成通过证据"这类误判。也是把"判断归模型"这条原则
在工具层补完整的最后一块。

---

### 2. 工具确认意图说明 + 会话主题摘要

**文档**：`07-phase4-proactive/ux-intent-and-session-summary-design.md`
状态标注：无状态行（2026-12-09 新写，SRS 把它列在"需求范围外"）

**设计要点（两个模块）**：

模块一「工具确认的一句话说明」：`terminal` / `write_file` 加可选参数
`intent: str = ""`（**绝不设 required**，缺省平滑退回纯事实展示）+
输入净化（单行化 + 截断，防 ANSI 伪造确认界面）；同时用**纯函数**从参数里
提取硬事实（terminal 的风险标签 + cwd；write_file 的动作类型 / 路径边界 / 行数变化），
确认界面按 `[目的] / [事实] / [详情]` 三段展示，危险提示只看代码不看 `intent`。

模块二「会话摘要」：`sessions` 表幂等补三列
`title`(≤20 字) / `latest_summary`(≤40 字) / `summary_seq`；
即时兜底（首条 user 前 24 字、末条消息前 36 字，零 LLM）+ 后台异步精修
（只传首条 user ≤200 字 + 最近 2-4 条 ≤200 字）；
用条件 `UPDATE ... WHERE summary_seq < ?` 防旧线程倒退覆盖；
`/sessions` 列表显示主题与进展。附 8 条测试清单。

**核实结果**：零实施。`grep "intent"` 在 `main.py` / `tools/*` / `core.py` 无命中；
`grep "latest_summary|summary_seq"` 零命中；`session_store._ensure_schema()`
里 `sessions` 的列只有 `id / created_at / updated_at / 三个 usage / locked_by / locked_at`
（`session_store.py:285-308`），没有 `title`。

**为什么值得做**：它是唯一直接改善"每天用起来顺不顺"的方案——确认弹窗看得懂、
`/sessions` 能认出来。而且额外体积 0 MB（不引入本地小模型这一点文档论证很扎实）。

---

### 3. 打断语义的阶段二、阶段三

**文档**：`04-hardening/interrupt-semantics-plan.md` §8「后续可选项」
**核实结果**：正文的四个位置已经全部实施（见 §二·16 的细节），但 §8 的三项后续全未做：

- **阶段二 批次上下文**：在 `turn_context` 的情况说明里加
  `[1/3] 已执行 / [2/3] 被打断 / [3/3] 未开始` 这种 N/M 标记。
  核实：`turn_context.RunRecord`（`turn_context.py:338`）只有
  `tool / summary / outcome / report` 四个字段，没有批次序号也没有总数；
  `build_stop_context()` 不输出任何 N/M。
- **阶段三 结构化字段 `_effect` / `_batch`**：未做，`strip_meta` 也没为它改过。
- **阶段四 并发**：未做（这是 C 类，见 §三）。

**规模**：小。阶段二只是在 `RunRecord` 加两个字段 + 渲染时带上。

> **✅ 2026-12-13 阶段二已做**（工作计划第一批第 2 项）
>
> 原文估的"加两个字段 + 渲染时带上"**低估了**：只加字段不够。
> `note_tool_result()` 只在工具**真的跑完**之后调用，被打断和未开始的调用
> 压根不进 `runs` —— 渲染出来只有 `[1/3]`，模型看到就断了。
>
> 实际改了四处：
> 1. `RunRecord` 加 `batch_index` / `batch_total`，`_batch_tag()` 渲染 `[i/N]`
>    （任一缺失就不渲染，兼容老路径）
> 2. `TurnContext.note_unexecuted(..., interrupted=False)` —— 给"没执行"的调用
>    也留记录，并用 `interrupted` 区分两种成因
> 3. `core.py:880` 循环改用 `enumerate(..., start=1)`，传 `_batch_idx` / `_batch_total`
> 4. `_backfill_pending_tool_calls`（未开始）与 `InterruptSignal` 分支（被打断）
>    各补一次 `note_unexecuted`
>
> 效果（实测渲染）：
> ```
> [1/3] terminal: ls -la       → 总用量 0
> [2/3] terminal: find ...     → 被打断(卡在确认阶段,未开始执行)
> [3/3] read_file: main.py     → 未开始(用户在此前请求了中断)
> ```
>
> **一处与方案的差异**：方案原文写 `[2/3] → 被打断（可能已部分执行）`，
> 但确认阶段被打断时工具**尚未开始**（`SKIPPED_TEXT` 的语义），所以
> 措辞改成"卡在确认阶段,未开始执行"。真正"执行到一半被打断"是
> `CANCELLED_TEXT` 的场景，走的是另一条路径。
>
> 验证：`tests/test_turn_context.py` 25 条（+7），变异测试 3/3 抓到
> （批次标记不渲染 / 被打断与未开始不区分 / 半截批次信息也渲染）。
> 全量 1052 passed。

---

### 4. `finish_reason` 截断检查

**文档**：`05-cross-platform/agent-concurrency-interrupt-survey.md` §12.4
（原文只给了"建议作为独立评估项"，没给完整方案——这是它的设计完成度短板）

**问题**：`max_tokens` 用尽 → 输出被截断 → 代码不检查 → 抢救式解析
（`core._parse_tool_arguments` 的策略 3）可能拿到不完整参数 → 静默执行。

**核实结果**：`grep "finish_reason"` 全库零命中，`llm.chat()` 拿到响应后
只取 `usage`、`reasoning_content`、`message`，从不看 `choices[0].finish_reason`
（`llm.py:243-260`）。**同时发现一处文档与代码不符**：
`module-guide.md:58` 声称 core "若遇 `finish_reason=="length"` 且工具 JSON 截断，
调 `arg_guard.guard()` 落盘草稿"——代码里没有这段，`arg_guard` 的触发条件是
"参数串结构不完整"，与 `finish_reason` 无关。

**规模**：小（检出 + 整批不执行），但需要先补一份小设计：截断时是"整批不执行"
（OpenCode 的做法）还是"只跳过截断的那条"。

> **✅ 2026-12-13 已做**（工作计划第一批第 3 项）
>
> **设计决策：整批不执行。** 理由不是"技术上做不到单条判断"，而是：
> `finish_reason` 是**响应级**信号，代码无法知道切在哪条 tool_call；而且被截断时，
> 后面没写完的调用可能在 JSON 里**根本不存在** —— 不是"某条残缺"，是"少了几条"。
> 加上 `prompt.py` 第 4 条本来就要求"一次只调用一个工具"，实际批次绝大多数是 1 条，
> 两种选法在常见情况等价，那就选更保守的。反向代价不对称：静默执行一条残缺的
> `write_file`，可能就是 12-01 那种 45 轮返工。
>
> **实施位置**（按"检测与编排分离"）：
>
> | 层 | 文件 | 改动 |
> |---|---|---|
> | 检测 | `llm.py` | `last_finish_reason` / `last_truncated`，与 `last_usage` 同模式；**不改 `chat()` 返回类型**（5 个调用方） |
> | 归一 | `llm.py` | `TRUNCATION_FINISH_REASONS = {"length", "max_tokens"}` |
> | 拦截 | `core.py` | tool_call 循环头部，与 `arg_guard` 同位置、同产出形态 |
> | 提示 | `core.py` | `_truncation_block_message()`，陈述不确定性，不替模型断言 |
> | 预防 | `prompt.py` | 第 7 条：告诉模型"单次输出上限 N token，长文件请分段" |
>
> **顺带修了一个更隐蔽的坑（白名单）**：`arg_guard.guard()` 原来第一行是
> `if tool_name not in TOOLS_WITH_PARTIAL: return None` —— 白名单把**整个判定**
> 都关掉了，terminal 走正则兜底时**连判都不判**。现在拆成两件事：
> 是否拦 → 所有工具；是否落证据文件 → 仍只 write_file。
> **这条比语义截断更容易发生**（长命令不触发 write_file 那套证据落盘）。
>
> **四路判据全实现**：
> ① 收到 tool_calls 且截断 → 整批不执行，每条都补 tool 消息（配对完整，否则 400）
> ② 未截断但参数走正则兜底 → 该条不执行（arg_guard，白名单已解耦）
> ③ 被截断且无 tool_calls → 文本照常返回 + 提示，**跳过 `_extract_memories`**
>    （半截回答抽出来的记忆本身就是错的）
> ④ provider 不返回 `finish_reason` → `getattr(..., False)`，行为不变，不假装检测过
>
> **已知局限（写进代码注释与提示文案）**：`finish_reason == "length"` 只能证明
> "这条响应被切了"，证明不了"切在参数里"。所以对"参数 JSON 完整但响应被截断"
> 的调用选择不执行，是**保守而非精确** —— 可能拦掉一条本来完好的调用。
> 提示文案里如实说了这点，并告诉模型"确认完整就原样重发"。
>
> 验证：`tests/test_finish_reason.py` 21 条，覆盖四路 + 向后兼容；变异测试 4/4
> 全抓到（不拦截 / 纯文本仍抽记忆 / 白名单重新关掉 / 去掉 max_tokens 归一）。
> 全量 1074 passed。

---

### 5. 两项定向重构（`architecture-review.md` §3）

**文档**：`99-scratch/architecture-review.md`（2026-08-21，12-09 有行数更新）
**核实结果**：三项里做了 1 项——

| # | 改动 | 状态 |
|---|---|---|
| 1 | core 注入族抽 `_inject_section(marker, block)` | ✅ 已做（2026-12-08，`core.py:1470`） |
| 2 | `main.py` 命令 if 链 → 分发表 | ❌ 未做（`main.py:441-636` 共 **15 处** `user_input.lower()` 分派判断：`startswith` 10 处、`==`/`in` 5 处） |
| 3 | `run_improvement` 局部 `import shutil` 提到顶部 | ❌ 未做（`core.py:1857` 仍是函数内 import） |

**注意一处文档自相矛盾**：本文 §4「明确不做：core 拆多文件（injections.py 等）」，
而 12-08 的 `next-steps` P1-3 又建议拆 `injections.py` / `interrupt.py`。
两份文档对同一件事给出了相反结论，且**后者晚三个月、依据是"已超 1500 行预警线 58%"**。
下次动 core 之前应该先明确以哪份为准（我的看法见 `quality-review-2026-12-12.md`：该拆）。

> **✅ 2026-12-13 已处理**（工作计划第一批第 5 项）
>
> **第 3 项（`import shutil`）已做。**
>
> **第 2 项（分发表）评估后不做**，改为补分派契约测试。三条依据：
> 1. 收益小 —— 命令约一两个月加一条，且加了还得同步改 `print_help()`，表省不掉
> 2. 风险落点差 —— 分派链零测试，且含两条**动数据**分支（`/sessions del` 删会话并
>    `reset()`、`/history del` 改历史并 `_persist_history()`）。分派写错不报错，
>    只静默走错分支
> 3. 成本从 0.5h 涨到 2–3h —— 三个特殊形状（`/resume` 双分支、`/mode` 混合条件、
>    `/sessions` 前缀吞子命令）都要单独处理，且正确做法是先补测试再改
>
> **替代方案已落地**：`tests/test_command_dispatch.py` 23 条，用 AST 读取分派条件
> 并对条件求值，断言"哪条输入走哪个分支"。变异测试 4/4 抓到。
>
> **本节 §4 的"明确不做 core 拆多文件"也已澄清**（见 `architecture-review.md`：
> 原文附了预警线「> 1500 行再考虑拆」，现已 2387 行，条件成立）。
>
> 详细记录写在 `architecture-review.md` §3，含将来真要做表时的形状（不是普通 dict：
> 精确 dict + 按长度降序的前缀列表 + `/mode` 特例 + handler 必须收原始 `user_input`）。

---

### 6. `retention.py` / `legacy_images.py` 接 CLI

**文档**：SRS `FR-3.3`「生命周期归档（模块已就绪，CLI 接入待排期）」+
`next-steps-2026-12-08.md` P1-4（建议加 `/archive`，先 `plan()` 预览再 `apply=True`）

**核实结果**：`grep "retention|legacy_images"` 在 `main.py` / `core.py` 零命中。
两个模块各自写完（`retention.py` 211 行、`legacy_images.py` 184 行），
都有 `apply=False` 的 dry-run 设计，但没有任何调用入口。

**规模**：小（一个斜杠命令 + 一次确认）。另外 `garage/` 已 1.4 GB，
三个旧库备份是主要体积，这件事顺手就能做。

> **✅ 2026-12-13 `retention` 接 CLI 已完成**（工作计划第一批第 4 项的一半）
>
> `main.py` 新增 `handle_archive_command()` + 主循环 `/archive` 分支：
> ```
> /archive          → 只出计划(dry-run,一个字节都不改)
> /archive apply    → 二次确认后真执行
> ```
> 设计要点：
> - **纯函数不碰 `input()`**，交互（y/N 确认）留在主循环 —— 这样命令可测
> - 默认 dry-run，要 `apply` 才动数据（`retention.plan()` 的注释原话：
>   "删历史不该是黑盒"）
> - 归档成 `garage/archive/history_YYYYMM.db` 独立库，**不是直接删**，还能回查
> - `plan()` / `run()` 抛异常都只返回提示，不让 REPL 崩
>
> 验证：`tests/test_archive_command.py` 13 条（dry-run 不改数据 / apply 真归档 /
> 近期会话不误删 / 幂等 / 大小写 / 异常兜底），变异测试 3/3 抓到
> （dry-run 变执行 2 failed / 预览谎称已执行 1 failed / apply 实际 dry-run 7 failed）。
> 全量 1087 passed。
>
> **⚠️ 2026-12-14 修复一个严重缺陷：上面那版"确认前就执行了"**
>
> 上面写的"确认后执行"是**假的**。实际链路：
> ```
> main.py:698  handle_archive_command(user_input, store)   ← apply 默认 False
>   └─ 函数内部 want_apply = apply or stem[1]=="apply"     ← 自己从文本认出了 apply
>     └─ 于是第一次调用就执行了归档
> main.py:700  然后才问 "确认执行归档? (y/N)"
>   └─ 选 N → 「已取消,什么都没改」                        ← 假话,数据早就改了
> ```
> 实测：会话数 1 → 0，用户还没被问。
>
> **根因：纯函数越界** —— `handle_archive_command` 既出计划又执行，
> 还从 `user_input` 里猜意图。更糟的是 `test_apply_keyword_in_text`
> **把这个 bug 测成了规格**（断言"文本里有 apply 就执行"），
> 所以它永远绿。
>
> **修法**（2026-12-14）：
> - `handle_archive_command` 去掉文本推断，`apply` 只由调用方显式传
> - 新增 `run_archive_command(agent, user_input, confirm)`，三段式
>   **计划 → 确认 → 执行**，`confirm` 注入（同 tools 的 `_confirm` 做法）
> - 主循环只负责把 `confirm` 接到真实终端
> - `test_apply_keyword_in_text` → `test_apply_keyword_in_text_does_not_execute`
> - 新增 `TestCommandOrder` 7 条，锁**顺序**而不只是纯函数返回值
>
> 变异验证 3/3：退回"纯函数自己猜 apply"(4 failed) /
> "先执行再问确认"(4 failed) / "确认结果被无视"(4 failed)。
>
> **尚未做（这一项的另一半）**：
> - `legacy_images.py` 没有对应 CLI —— 它处理的是"历史内嵌 base64 图片导出"，
>   与 `/archive` 语义不同，需要单独定一个 `/images export` 之类的命令
> - **`garage/` 里 1.3 GB 旧备份的清理**：那是历史遗留文件，不是 retention 的
>   职责范围（retention 管的是数据库里的会话），需要人工确认后手动删
> - 存量超长记忆拆分（#11）—— 改的是用户数据，需先给分类清单确认

---

### 7. 压缩器「每 5 次基于磁盘原文重建摘要」

**文档**：`02-phase2-memory/phase2.2_plan.md` §8 决策点表第 4 行
（默认值写着"每 5 次基于磁盘原文重建摘要"，目的是"防误差累积"）

**核实结果**：`compressor.py` 只有 `_consecutive_failures` / `paused` 两个计数器，
没有任何"压缩次数"计数，也没有"从归档重建摘要"的代码路径。
`_summarize_prefix` 永远走"旧摘要 + 新块"的滚动方式（`compressor.py:205-273`）。

**规模**：小-中（要读 `tool_result_archive` + 一次全量摘要），但**优先级低**——
文档自己也写"摘要漂移出现时"再做。

---

### 8. 检查项沉淀（check 库 / 机制笔记）

**文档**：`07-phase4-proactive/phase4-step1-plan-criteria-design.md` §7
（`phase4-implementation-report.md` §9「未完成」也列了：`检查项沉淀`）

**设计轮廓**：把本步跑出来的判据条沉淀成可复用的 check 库；另建"机制笔记"
（因果链，能外推）。文档明确写"等本步跑出真实条目再建，否则是个空库"——
这是**刻意推迟**，不是遗漏。

**核实结果**：无 `check` 库、无对应模块、无相关 CLI。`turn_context` 只解析单次计划文件。

**规模**：待定，**不建议现在做**——先攒够真实条目。

---

### 9. 四区上下文装配（Context Assembler）

> ⛔ **【已作废】（2026-12-15）** 作者决定**推翻现有所有四区/Zone 4 设计**。本条不再是待办，仅保留作过程记录。

**文档**：`90-research/system1-and-context-assembly-eval.md` §2.3
性质：评估备忘，但方案本身已经具体到分区

**设计要点**：底层事实库（SQLite `messages`，只增不改）与发送侧投影（按四区装配）分离：
Zone 1 静态前缀 / Zone 2 只追加的固化历史 / Zone 3 可分部替换（记忆、教训、
任务状态槽位，放在 Zone 2 之后）/ Zone 4 旁路任务独立拼接（不走主对话前缀）。
配了一段很关键的算账：主对话中间删 2000 token 看似省 10%，实际因缓存击穿费用涨 27 倍。

**核实结果**：Zone 1/2/3 事实上**已经部分存在**（`_inject_section` 的分段顺序
就是"静态在前、动态在后"），但没有抽象成 Zone 概念，也没有 Zone 4 ——
所有旁路调用（记忆抽取、教训生成、`expand_query`、L2 摘要）各自拼 messages。
`grep "Assembler|Zone"` 零命中。

**规模**：大。Zone 4 值得做的理由**不是"最贵"**（2026-12-13 修正：记忆抽取每次
`chat()` 只调 1 次，不是每工具轮），而是它**唯一能按任务独立拼接、不污染主对话前缀**：
- 旁路调用的输入本该是"最近 1 轮 + 报错日志 + 目标源码"，现在各自拼整段历史
  （抽取是"每条消息截 500 字全发"，`memory.py:238`）
- 它们都在主前缀**之外**，怎么改都不会击穿 Zone 1/2 的缓存
- 顺带解决"抽取阻塞在 `return final_text` 之前"这个体感问题（用户要等它跑完才看到答案）

---

### 10. `.exe` 打包 / 自动更新 / 反馈回传

**文档**：同上 §3（可行性备忘，不是实施方案）
**核实结果**：零实施。打包相关的三个已知改造点也都没动
（`self_improve.py` 用 `sys.executable` 跑 pytest、`terminal` 依赖外部 git-bash、
`garage/` 与 `session.db` 落在程序目录附近）。

**规模**：大，且**顺序偏后**——先有稳定交付流再谈分发。

---

### 11. 存量 5 条超长记忆拆分

**文档**：`07-phase4-proactive/phase4-step2-memory-injection-design.md` §8.5「仍然欠着的」
**核实结果**：`memory.py` 的 `MAX_FACT_CHARS=120` 与 `_clip_fact()` 只作用于**新抽取**；
库里 5 条 280~355 字的老条目不会被截断，仍会独占 400 字符注入预算。
另外 §8.5 还欠三条：标定样本只有 21 条、注入层没用 LoCoMo 评估过、hits 正反馈。

**规模**：极小（一次性迁移脚本 + 人工过一遍），但这是"记忆用起来像没用"的直接原因之一。

---

## 二、B 类：方案完整、只做了一部分

### 12. 输入层常驻 Application（五步做了两步半）

**文档**：`05-cross-platform/input-architecture-v2-design.md`（2026-11-11）
状态标注：设计阶段，未实施 —— **这个标注已经过时**。

| 步 | 内容 | 核实结果 |
|---|---|---|
| 1 | `ui.raw()` 线程安全（`run_in_terminal` + 探测） | ✅ 已做：`ui.py:319 safe_print`、`ui.py:300 set_active_app`、`ui.py:306 _printing_app`，并有 `tests/test_output_thread_safety.py` 专门测 DeadApp/BrokenApp 降级 |
| 2 | 双队列 + agent 检查点改读 queue | ⚠️ 只做了抽象：`input_source.py:78 QueueSource` 已写、有测试，但 **core 用的仍是 `ListenerSource`**（`core.py:591`），两个 queue 从未被 main 创建 |
| 3 | `pt_app.py`（Application + 输入区 + 状态栏） | ❌ 无此文件 |
| 4 | `main.py` 主循环改造（`app.run()` + agent 线程） | ❌ 未改，仍是同步 `while True` + `read_input_with_drop` |
| 5 | 删 msvcrt 监听器 | ❌ 未删，`core._InterruptListener` 完整存在（`core.py:262-458`） |

**同一件事的另一个版本**：`05-cross-platform/prompt-toolkit-migration-plan.md`
（2026-10-16）第 3 步给了一个更保守的方案——
"先不追求工具运行中可打断，只补一个 POSIX 的 `select`+`termios` 实现，
修复 Linux 上 `/p` 失效的缺陷"。**这一条也没做**：
`grep "termios|select.select|tty.setcbreak"` 全库零命中，
`_InterruptListener` 只有 `import msvcrt` 一条路，`ImportError` 就直接 `pass`
（`core.py:297-304`）。也就是说**在 Linux/macOS 上，工具执行期间的 `/p` 完全不可用**。

**两者关系**：migration-plan 是保守版（10-16），v2 是完整版（11-11）。
v2 的第 1 步已经回过头把 migration-plan 第 4 步（输出层适配）做了一半。
如果要推进，**建议先做 migration-plan 第 3 步那个最小方案**（跨平台打断，
独立可验证、不碰 main 主循环），再决定要不要上 v2 的 3-5 步。

---

### 13. `screenshot` 工具

**文档**：`06-multimodal/vision-and-screenshot-design.md` §5.4
**核实结果**：`tools/screenshot.py` 是 67 行纯注释占位，文件头写明
"2026-11-10 用户明确：截屏 tool 要考虑多平台，先占位先不做"，且**未在
`tools/__init__.py` 注册**（导入列表里只有 6 个：terminal / read_file /
write_file / web_search / web_extract / read_image）。

`read_image` 那一半已经做完了：`_multimodal` 契约、`registry._normalize_result`
透传、`core._tool_content` 拼多部分 content、`UNTRUSTED_NOTE`、图片落盘不入库
（`garage/_img/`）全都在。所以截图只要接上现成基础设施。

**实现前要定的三件事（文档已列，仍未定）**：截屏范围（全屏 / 窗口 / 区域）、
各平台实现分支、存哪。
**已知的坑也记了**：多显示器负坐标、DPI 缩放、macOS 屏幕录制授权、
Windows `SetProcessDpiAwareness`、截图必含隐私 → 确认措辞要比 read_image 更醒目。

**规模**：中（Windows 分支实测可用，Linux/macOS 需现场验）。

---

### 14. 临时产物登记与询问清除

**文档**：`05-cross-platform/temp-artifact-registry-design.md`（2026-10-19）
状态标注：未实现（用户明确"这个 feature 可以先不实现"）

**已经做掉的三块**：
- 输入侧 `pastes/*.txt` 的轮末静默清理（`input_layer.take_round_files` +
  `core._cleanup_round_temp_files`，挂在 `chat()` 的 finally）
- 快照差集方案本身已经验证可行：`core._report_garage_changes()`
  在 autopilot 下拍快照、轮末做差集、报"本轮 garage 新增 N 项"
- 确认交互的复用点（`_confirm_provider`）现成

**还缺的一块**：把"只报告"升级成"询问是否一键清除"
（`y=全部清除 / n=保留 / 编号=只删指定`）。另外文档 §5 列的四个问题仍未回答
（工作区范围、要排除哪些目录、用户自己建的文件怎么说、与 write_file 项目外确认是否重复提示）。

**规模**：小-中。但因为用户当初明确说"可以先不实现"，它属于"有设计、被主动搁置"。

---

### 15. 持久层占位文案（打断语义的最后半步）

**文档**：`04-hardening/interrupt-semantics-plan.md` §4.2 步骤 5、6
**已做**：`SKIPPED_TEXT`（`[未执行]`，无副作用）、`CANCELLED_TEXT`（`[结果未知]`，
可能已有副作用）、`INTERRUPTED_RESULT_NOTE`（真实结果 + 中断附注）三个常量都在，
用法也对：确认环节打断用 SKIPPED（`core.py:937`）、批次后续调用用 SKIPPED
（`_backfill_pending_tool_calls`）、执行完成但有中断用附注（`core.py:1021`）。
`NOOP_MARKERS` 也加了 `[未执行]` 和 `[结果未知]`（`lessons.py:44-50`）。

**未做（方案里的位置 ④ + 步骤 6 的一半）**：持久层兜底文案仍是
`MISSING_TOOL_REPLY = "[工具结果缺失:该次调用未执行或被中断]"`
（`session_store.py:58`），方案要求改成明确表达不确定性的
`[结果未知] 这次调用的结果没有记录，可能执行了也可能没有——无法确定是否产生了副作用`。

**这个残留的影响有多大（2026-12-13 收窄，见勘误③）**：
`MISSING_TOOL_REPLY` **不在 `NOOP_MARKERS` 里**，`is_tool_error()` 对它返回
`False`（= 成功）—— 实测确认。但**今天并没有错误率被污染**：4 个调用点
（`registry.py:324`、`core.py:929/1802`、`tool_guardrails.py:242`）拿的都是
`dispatch()` 的返回值，而占位是 `repair_tool_pairing()` 直接写进 history 的
（`session_store.py:181`），两条路不交汇。

真正的两个问题：
1. **给模型的话不够明确** —— 方案位置 ④ 想要的是"可能已产生副作用"，
   现在只说"缺失"，模型无法判断要不要先核实。
2. **潜在不一致** —— `NOOP_MARKERS` 的语义是"这些前缀 = 非成功"，
   而这个前缀不匹配。将来任何"读 history 判定"的消费方都会读错。

（改法：换前缀为 `[结果未知]`，或直接加进 `NOOP_MARKERS`。）

**规模**：极小，两行改动 + 一条测试（方案 §5.3 已经写好了测试名
`test_repair_uses_unknown_not_skipped`，但那**不是**现在需要的，
需要的是"占位不算成功"）。

> **✅ 2026-12-13 已修**（工作计划第一批第 1 项）
>
> `session_store.py:79` 改为：
> ```
> MISSING_TOOL_REPLY = (
>     "[结果未知] 这次调用的结果没有记录 —— 可能执行了也可能没有,"
>     "无法确定是否产生了副作用。请不要假设它成功了;需要的话先核实再决定下一步。"
> )
> ```
> **前缀选 `[结果未知]` 而不是加进 NOOP_MARKERS**：同段注释写明设计意图是
> 「两个占位都以 [...] 开头,便于 NOOP_MARKERS 用前缀识别」。沿用
> `CANCELLED_TEXT` 的前缀最省事，也让三者语义成族（`[未执行]` / `[结果未知]` ×2）。
>
> 没有用 `[未执行]` —— 那会声称"一定没有副作用"，而自愈场景的真实处境是
> "不知道"，用错前缀会诱导模型直接重试一个可能已改文件的调用。
>
> 验证：三处占位 `is_tool_error` 现在全为 True；反向（正常输出、EXIT CODE: 0）不误判。
> `tests/test_interrupt_semantics.py` 扩到 12 条，新增 3 条（占位前缀命中 NOOP_MARKERS /
> 不能用 [未执行] / 前缀应为 [结果未知]）。变异测试 2/2 抓到（退回原文案 3 failed、
> 改成 [未执行] 2 failed）。

---

## 三、C 类：有设计但已决定不做 / 已被推翻（别当成待办）

| 内容 | 文档 | 结论与依据 |
|---|---|---|
| **收尾验证门（P1b 判决者版）** | `04-hardening/p1b-verification-design.md` | **结论已被推翻**。346 行硬规则实测三次踩坑（`.bat` 不在豁免名单、只认全量 pytest、"上限 2 次"按轮清零），09-16 退成"只陈述事实"。文档头部已标"结论已被推翻" |
| **历史层路线 5（原子批次）** | `04-hardening/arch-history-experiment.md` | **技术最优但未采纳**。与"Ctrl+C 保住已完成的工具结果"互斥，而后者是高频操作 |
| **历史层"落库不变式 / 快照回滚 / 事件溯源"** | 同上 | 三项均"未实现，论证不采纳" |
| **工具并发执行** | `agent-concurrency-interrupt-survey.md` §12.1 / `interrupt-semantics-plan.md` 阶段四 | 报告结论是"**不推荐现在做**"。前提（冲突判定规则、批次上下文）都没就绪；替代方案是 prompt 里要求"一次只调一个"，零成本、效果待观察 |
| **知识图谱记忆** | `90-research/knowledge-graph-memory-survey.md` §5.2 | "**现在不该上**"，五条理由（场景不匹配、抽取模型可能不够强、写入成本打在短板上、34 条记忆规模远未到、图不可读）。§5.4 给了最小路径和影子模式，但明确是"如果要做" |
| **Laya / Jev System 1 小模型** | `system1-and-context-assembly-eval.md` §1.3 | "近期不进主链路"，Jev 不建议引入 |
| **core 拆多文件** | `architecture-review.md` §4 | 原文"明确不做"，但 12-08 的 next-steps 又建议做 —— **两份文档矛盾**，需要拍板（见 §五） |
| **`tools/search_files.py`** | `roadmap.md` Phase 1 | 决定不做（terminal 已完全覆盖，10-16） |
| **多图拼贴 read_image / 看图自动检测** | `phase4-implementation-report.md` §9 | 决定不做（前者降清晰度，后者会变成替模型判断） |
| **多项目独立记忆/技能** | `phase3-research.md` §7 / `discussion-notes.md` | 明确不做 |
| **`verify_stop` 的 `[SHELL:` 补丁** | `tool-result-structuring-design.md` §3.6 | 文件已删，随结构化一起消失，无需单独处理 |

**另有一份"非本项目设计"**：`docs/skills-drafts/ad-hoc-verification/SKILL.md` ——
Hermes 写的临时验证脚本规范，`version 1.0.0`，但放在 `skills-drafts/`（未跟踪目录），
**没有装进 `skills/`**。如果要让它生效，复制到 `skills/ad-hoc-verification/` 即可。

---

## 四、D 类：只有一行目标、没有设计文档（不属本次范围，但你可能会问）

`roadmap.md` 与 `SRS §5` 里这些**只有目标、没有方案**，所以没算进上面的清单：

| 项 | 出处 | 备注 |
|---|---|---|
| Cron 定时调度 | roadmap Phase 4 | 连"任务表长什么样"都没定 |
| Gateway（Telegram/Discord/邮件） | roadmap Phase 4 | 同上 |
| Sub-agent 委派 | roadmap Phase 4 | 同上；`tasks.py` 文档里提过"需要树的场景是子 Agent 委派" |
| Plugin 系统 | roadmap Phase 4 | 同上 |
| MCP Client | roadmap Phase 5+ / next-steps P2-2 | next-steps 给了"接入轻量 MCP Client"的方向，无设计 |
| GUI | roadmap / `interaction_mode.subscribe()` 已预留接口 | 接口在，界面无 |
| 流式输出 | next-steps P1-2 | 有改法要点（`LLMClient` 加 `stream=True`，累积 tool_calls 分片与 usage），无设计文档 |
| 树形历史 / 语音 / 桌面端 UI | roadmap Phase 5+ | 一句话 |

**判断**：这八项里，只有"流式输出"和"MCP"在 next-steps 里写到了实施的粒度，
其余都还是方向。把它们当待办去做，容易重演"为了功能看起来完整而加"的老问题。

---

## 五、本次核实中发现的文档与代码不符（先修标注，再谈实施）

这些不是"未实施的设计"，而是**状态标注本身错了**，会误导后续排期。
**全部七条已于 2026-12-13 处理完毕**（标 ✅）。

| 文档 | 标注 / 说法 | 实际 |
|---|---|---|
| `input-architecture-v2-design.md` | "设计阶段，未实施" | 第 1 步已完成、第 2 步抽象已完成 —— **✅ 12-13 已改标注** |
| `interrupt-semantics-plan.md` | "待评审（未动手改代码）" | 正文四个位置全部实施，只剩步骤 5-6 的一半 —— **✅ 12-13 已改标注** |
| `architecture-review.md` | "明确不做：core 拆多文件" | 与 `next-steps` P1-3 直接冲突（后者晚三个月）—— **✅ 12-13 已澄清**：原文附了预警线「> 1500 行再考虑拆」，现已 2372 行，条件成立。两份文档不再矛盾（当时不拆对，现在该拆） |
| `module-guide.md:58` | core "遇 `finish_reason==length` 调 `arg_guard.guard()`" | 全库无 `finish_reason` 引用 —— **✅ 12-13 已改** |
| `memory-system.md:91` | "改进设计（**未实现**）→ phase4-step2…" | phase4-step2 **已于 12-07 实现** —— **✅ 12-13 已改** |
| `docs/README.md:106` | `interrupt-semantics-plan` = "待实施，含一个真 bug" | 真 bug 已修（真实结果被占位顶掉那处，`core.py:1006-1022`） —— **✅ 12-13 已改**（同文件第 60 行本来写的是"已实施"，两处自相矛盾，一并消除） |
| `SRS FR-2.4` | 护栏"不越权阻断（**硬停条件除外**）" | 护栏 `action` 只有 `allow` / `report`，无任何硬停（`tool_guardrails.py:149-171`）—— **✅ 12-13 已删去该括注** |

---

## 六、建议的推进顺序

按"改完立刻能感觉到"排序，不按文档年份：

**第一批（各半天到一天，合计约 3 天）**
1. 持久层占位文案 + `NOOP_MARKERS`（#15，两行 —— 理由见勘误③：不是"堵错误率污染"，而是给模型的话要明确 + 消除潜在不一致）
2. 打断语义阶段二 批次上下文（#3，`RunRecord` 加字段 + 批次参数）
3. `finish_reason` 检查（#4，先补一页小设计；可循 `arg_guard` 的"不执行 + 摆事实"先例）
4. 存量超长记忆拆分 + `retention` 接 CLI（#11、#6）
5. `architecture-review` 第 2、3 项定向重构（#5）

**第二批（各 1-3 天）**
6. 工具结果结构化（#1）—— 收益最持久，先加字段跑并行对照
7. 工具确认意图说明 + 会话摘要（#2）—— 直接改善日常手感
8. 临时产物询问清除（#14）
9. `screenshot`（#13）

**第三批（需要单独排期和真机验证）**
10. 跨平台打断（保守版：POSIX `select`+`termios`，见 #12 的 migration-plan 第 3 步）
11. 输入层 v2 第 3-5 步 / 流式输出
12. ~~四区 Context Assembler 的 Zone 4（#9）—— 唯一能按任务独立拼接、不污染主前缀的旁路~~ ⛔ **已作废**（12-15）
13. `.exe` 打包（#10）

**暂不排期**：检查项沉淀（#11 的 check 库）、并发、知识图谱、Cron/Gateway/Sub-agent/Plugin/GUI。

---

## 附：核实方式

对每份文档的"改动清单"逐条 grep 关键字后读源码确认，主要证据：
`grep -rn "ToolResult|is_error|error_kind"`、`grep -rn "intent|latest_summary|summary_seq|title"`、
`grep -rn "QueueSource|set_active_app|run_in_terminal|Application("`、
`grep -rn "termios|select.select|msvcrt.kbhit"`、`grep -rn "finish_reason|max_tokens"`、
`grep -rn "retention|legacy_images"`、`grep -rn "MISSING_TOOL_REPLY|SKIPPED_TEXT|CANCELLED_TEXT"`，
以及通读 `core.py`（全 2373 行）、`session_store.py`（schema 段）、`compressor.py`、
`turn_context.py`、`tools/__init__.py`、`input_source.py`、`ui.py`、`main.py`、`lessons.py`。
未运行测试（本次只做静态核实）。
