# Runtime 目录导航与当前业务逻辑

2026-12-21 · 整理自 `D:\Engineering\dummy` 工作区（`feat/memory-subsystem-design`，HEAD `42a78d4` 加未提交改动）· [路线图](../00-overview/roadmap.md) · [文档总导航](../README.md)

本文干两件事：**（一）目录怎么读**；**（二）现在的 runtime 业务逻辑是什么**（以代码为准，每条给行号）。决策与优先级以路线图为准，实验原貌以各文档为准。

---

## 一　目录结构

按作用分五组（2026-12-21 整理，旧平铺文件已迁入）：

| 目录 | 内容 | 入口 |
|---|---|---|
| `design/` | 研究基线 R0.1~R0.5（现状、场景、生命周期、验收 V01~V25、实时交互），R1 执行控制对照实验，R2.1 总体架构、R2.2 迁移与验收 | [R0.1 现状盘点](design/R0.1-inventory.md) → [R2.1 架构](design/R2.1-runtime-architecture.md) |
| `research/r2.3`~`r2.6` | 上下文供给四轮实验。每轮：`protocol` 方案 → 冻结数据 json → `findings` 结论 | [R2.6 Context 总体架构](research/r2.6/R2.6-architecture.md) · [接口与验收 C01~C12](research/r2.6/R2.6-contracts.md) |
| `research/p4.1`~`p4.4`、`research/p5` | 检索与适用性：候选展开、窗口扩大、跨语言改写、主体归属、P5 切换评审 | [P4.1](research/p4.1/P4.1-live-findings.md) → [P5](research/p5/P5-findings.md) |
| `research/` 根 | 专题研究：`review-20261220.md` 总览（含外部方案全景、五个核心问题、独立架构评审）、`binding`（主体/证据/撤销）、`continuity`（持续协作）、`retrieval`（上下文与主动检索）、`quote-probe`（原话实验） | [review-20261220](research/review-20261220.md) |
| `delivery/m6/` | M6 路线评审 + M6.0~M6.2 交付记录（基线、未决写入保护、目标与修订） | [M6 主线评审](delivery/m6/M6-route-review-20261220.md) |
| `acceptance/` | M6.3 任务切换、M6.4 恢复与仅预览、2026-12-20 综合验收（含修复与复测） | [综合验收](acceptance/continuity-acceptance-20261220.md) |
| `live-trials/` | 真实模型分轮验收包：`README`（派工/预算）、`cases.md`（六套场景卡）、`report.md`、AB / CD 复核、`prepare.py` / `trial_runner.py` / `check.py` | [验收包](live-trials/README.md) |

**编号约定**（详见[路线图](../00-overview/roadmap.md#names)）：
- **M1~M6**：运行时线（Agent Runtime 控授权/派发/回执；Task Runtime 管目标/修订/进度）。M6 是当前主线。
- **P1~P5**：上下文线（选材、缺口与预算）。P4 = 自动供给 + 有限只读补查；P4.1~P4.4 分别补候选展开、窗口扩大、跨语言改写、主体归属；P5 是「能否移除旧关键词路由」的评审（暂缓）。
- **R0~R2.6**：研究与设计编号（R2.3~R2.6 即上面的上下文实验）。
- **V01~V25**：业务验收项（[R0.4](design/R0.4-acceptance.md)）；**C01~C12**：上下文接口与验收项（[R2.6-contracts](research/r2.6/R2.6-contracts.md)）。
- `M6.x-acceptance` / `-goals` 等是 **M6 编号**，不要和[模块指南](../00-overview/module-guide.md) 里的模块 M6（工具执行层）混。

**已删**：`HANDOFF-2026-12-19.md`、`HANDOFF-2026-12-20.md`（交接文件，已不再维护；关键结论已并入路线图、综合验收和本页第二节）。曾指向它们的链接已改为指向路线图或去掉链接。

---

## 二　现在 runtime 的业务逻辑

一句话：**dummy 是「单进程、单前台、串行执行」的个人助理 CLI**。Runtime 管四件事：**一次轮到哪（会话/运行段）、这次能做什么（目标·修订·预览·未决）、派发前怎么把关、做完怎么记账和恢复**。下面按「一次请求从输入到交付」的顺序，再讲任务生命周期。

### 1. 身份与所有权：会话、运行段、owner

- 一个会话（session，`sessions` 表）就是一段可恢复的对话历史 + 控制状态 + 任务。`main.py` 启动时**不建会话**；第一次 `chat()` 调 `_ensure_session()`（core.py:2131）时才建（`create_session`），避免 `/resume` 前误建空会话。
- 每个 Agent 进程启动时随机生成一个**所有者的 owner 标识**（`_new_owner()`，core.py:1737，形如 `pid:<pid>:<时间戳>:<uuid>`）。这是「运行段」的身份：进程重启或 `/resume` 后 owner 变化（core.py:2968），旧 owner 的迟到动作不认。
- 会话锁：`acquire_session_lock`（session_store.py:2437），24h TTL（`LOCK_TTL_SECONDS`），`locked_by` 为其他活进程时 `resume_session` 询问是否强制接管（core.py:2957）。启动时 `stale_locks.clean_stale_locks` 清掉「持有进程已不存在」的锁（main.py:640 附近）。
- **第一次 `/task set` / `/task new` 之后，前台任务有自己的 `id` 和 `revision`（`task_ref = (id, revision)`）**。会话控制状态 `control_state ∈ {ready, paused, cancelled}`（`set_control`，session_store.py:1058）。
- `runtime_snapshot(sid)`（session_store.py:1043）一次读出 `state / owner / pending / task / custom_prompt`，是几乎所有运行时判断的输入。

### 2. 一轮对话的主路径（`chat` → `_chat_impl`）

入口 `DummyAgent.chat`（core.py:639）：

1. `_ensure_session()` 建/绑定会话；读 `runtime_snapshot` 检查 `owner` 是否自己、`state` 是否 `ready`——不满足直接返回 `INTERRUPTED_TEXT`（提示用 `/recovery`）。这是 M4「接管/暂停后旧请求不得越权」的第一道门（core.py:660-664）。
2. 建本轮身份：`_turn_id`（uuid）、`_task_ref = task_ref(snapshot["task"])`、`Lookup(user_input)` 补查器（`context_lookup.Lookup`）、`busy.begin(_inbox_key())` 开始收忙时输入；POSIX 下启动整行读取线程。
3. 进入 `_chat_impl`（core.py:925），用 `try/finally` 保证无论正常返回/异常/Ctrl+C 都走 `finally`：`busy.finish()` 收走本轮未发送的补充、`_settle_history()` 补齐 tool 配对并落库（core.py:1602）、清理临时文件、autopilot 下报告 garage 新增、`drain()` 清残留打断。

`_chat_impl` 的循环（最多 `MAX_TOOL_TURNS = 100` 轮，可由 `DUMMY_MAX_TOOL_TURNS` 覆盖）：

| 步骤 | 做什么 | 关键代码 |
|---|---|---|
| 0 轮初注入 | 全量按「静态在前、动态在后」往 system 里注入：cwd、workspace、技能索引、记忆（仅普通会话）、教训（仅普通会话）、日期；`_context_needs = task_context.needs(user_input)` 决定要不要注入活动/历史 | core.py:960-985 |
| 1 追加用户消息 | `_append_user_turn` 标记 `_meta.turn`、`task_id`、`task_revision`，若刚 `/resume` 则标 `resume_boundary`；落库 | core.py:1000-1010 |
| 2a 调模型 | `busy.stage("等待模型回复")`；先查 `runtime_snapshot`（owner/state/task_ref 变了就 `_stop_waiting`）；`_build_request(snapshot)` 组装请求副本；再查 `busy.stopped()`；查工具目录（`lookup_context` 的枚举/提示按需改；**仅预览**只留 `read_file`/`lookup_context`）；若 `snapshot["pending"]` 则 `tools=[]`（不许再动作） | core.py:1040-1075 |
| 2b 判定返回 | 无 `tool_calls` → 最终文本路径（下方「收尾」）；有 `tool_calls` → 写进历史，若**仅预览**且批内含非只读工具 → `_finish_preview`（整批不执行，再要一份纯文本交付）| core.py:1076-1112 |
| 2c 截断保护 | `llm.last_truncated` 为真（`finish_reason` 截断）→ 整批**不执行**、每个 call 补一条 tool 占位+存残骸，continue | core.py:1140-1185 |
| 2d 逐个派发 | 每个 tool_call：先 `before_dispatch()`（忙时停止/暂停）→ `arg_guard.guard` → **`_stale_target`**（显式任务的写前文件版本检查）→ **`_dispatch_recorded`**（登记尝试 → 执行 → 记回执）；`PendingAttemptError` 整批停；`InterruptSignal` 按阶段写占位/结果 | core.py:1210-1330 |
| 2e 打断/转向 | 检查点 A（工具后）与 B（批末）消费 `/p`：有转向文本就 `_append_revision` 后 continue；没有就闭合本轮（`close_interrupted_tool_sequence`）返回 `INTERRUPTED_TEXT`。`busy.restricted()` 时把忙时补充 `_apply_busy_notes` 后继续 | core.py:1370-1560 |

### 3. 请求副本怎么拼（`_build_request`, core.py:778）

- 从 `self.history` 去 `_meta` 得到 `request` 副本（不动持久历史）；`_check_request_sources` 复核上一轮引用的记忆/历史/教训是否还有效，失效则整组撤掉，在 system 里标「证据范围: 先前资料已变化或无法复核」。
- 刚 resume/switch 后第一条用户消息前加运行时标记（`[运行时：以下是切换任务后的新输入，旧批准不再有效]` 或 `[运行时：以下是恢复会话后的新输入]`）。
- 本轮有修订 → system 末尾加一句「用户已补充或修订要求，重新核对…」。
- `snapshot["pending"]` 非空 → 重置补查范围 + system 加「有未决操作，执行情况未知。仅回答问题，不得重试。请用 /recovery 核实。」
- `Lookup.materialize` 把本轮 `lookup_context` 取到的正文从 token 还原进**本次请求副本**（历史/日志/摘要里只有占位「[补查资料仅限当轮]」）。
- `task_context.assemble` 组装摘要/活动/收尾计划对照；显式任务再把「当前任务（第 N 版）：{目标, 补充, 旧验证失效需重新读取}」前置到最后一条**非合成** user 消息上（core.py:822-830）。预览态另加「本任务仅预览…」。

### 4. 目标、修订与忙时补充（Task Runtime）

- 数据都在 SQLite：`foreground_tasks`（每会话最多一条：id、revision、goal、notes、cwd、preview）、`suspended_tasks`（挂起任务：goal、notes、cwd、preview、history、return_depth、status）、`task_files`（任务文件版本）、`runtime_attempts`（操作尝试）。
- `/task set <目标>` 建任务 v1（重复 set 被拒，要 `revise`）；`/task revise <完整目标>` 替换目标与补充并把 `revision+1`；`/task clear` 删任务编号、目标、补充、文件版本（保留对话与未决）；`/task` 看状态；`/task list` 看挂起与**返回顺序**；`/task amend <编号> <完整目标>` 改挂起任务的完整目标（`amend_suspended`, session_store.py:943）。命令处理在 `task_command`（core.py:1908），数据操作在 `update_task`（session_store.py:1016）。
- **版本是执行资格的钥匙**：`task_ref=(id, revision)` 在派发前、确认后、执行前后都被比对（`_dispatch_restricted` core.py:1829、`prepare_attempt` session_store.py:1074）。修订不会撤销在途效果，也不解除未决保护。旧版本的行动/确认一律拒绝（`task_ref` 不一致 → `prepare_attempt` 返回 None → `InterruptSignal(phase="before")`）。
- **忙时输入**（`input_source.BusyInput`，input_source.py:219）：
  - `/pause` `/cancel` → 立即限后续派发 + 落库控制状态；`/status` 查阶段；`/p` 停后续派发；
  - **普通正文** → 进 `_notes`，在下一次工具批之前由 `_apply_busy_notes` → `_append_revision` 变成一条 user 修订：`_persist_revision` 用 `save_history(task_note=...)` 在同一事务里 `revision+1` 并追加 notes；`_task_ref` 随之更新（core.py:849-869, 1157-1163）；
  - 命令/确认类（`/xxx`、`y/n`）**不当补充**，进 `_held` 挂起等 `/inbox`；每轮结束 `finish()` 把剩余 notes 也转入 `_held`。收件箱只在**内存**里，按 `(session_id[, active_task_id])` 隔离（`_inbox_key`）；`/inbox send` 显式合并发送、`/inbox clear` 丢弃（main.py:484）。
  - `BusyInput.redirect()` 表示用户明确转向：隔离停止前的补充。
- **补充的落库路径**：`_persist_revision`（core.py:862）→ `save_history(task_note=(expected_ref, text))`（session_store.py:1169）在 `BEGIN IMMEDIATE` 里确认 `task_ref` 没变才 `revision+1, notes=[...旧, 新]`，变了抛 `RuntimeError`（补充不写到别的目标上）。但**尚未发送的收件箱内容不进库**，只在进程内存里（见 `M6.3`「收件箱仍仅在内存」）。

### 5. 单前台任务切换（M6.3 / 生命周期）

逻辑全在 `SessionStore._switch_task`（session_store.py:953），在一个 `BEGIN IMMEDIATE` 事务里做完：

1. 检查前提：`task_ref` 未被别人改、控制状态 `ready`、本会话**无未决尝试**（有则拒绝）。
2. 记 `return_depth`（插入栈深度）：`new`/`switch` 把当前任务压到「返回栈」；`back` 取深度最大的挂起任务返回（`/task back preview` 且**恰好一个**挂起才自动选；多个候选要按编号）。
3. 把当前前台任务的**非 system 消息**序列化成 `history` 存进 `suspended_tasks`，再删前台行；把目标挂起任务的 `history` 装回前台（失败整笔回滚）。
4. `preview` 开关随任务存；`back preview` 时若目标非预览则在同事务里 `preview=1, revision+1`。
- **`/task done` / `/task cancel`**：`closing` 值 `completed`/`cancelled` 写入挂起行（status 非 `suspended`，不可再 switch），并返回上一级；没有上一级就是无前台任务。`/task history` 列结束记录。两者都不调模型、不启动工具、不继承旧批准。`/task clear` 则完全删除任务身份（编号不可再切回）但不挂起、不登记完成。
- 切换时走的是 `save_history(..., switch=switch)` 这条路径（`_switch_task` 返回的 history 直接替换 `self.history`），`_activate_task`（core.py:1866）随后换：`_active_task_id`、清 `_independent`/`_file_alerts`/`_write_check`、新 `_activation` 标记（使旧工具检查失效）、`terminal.bind_directory((sid, task_id), cwd, restore=True)` 恢复该任务的终端目录、`TurnContext`、`workspace.set_plan_session(sid, task_id)`（计划文件按任务分开）、`_ensure_session()`。
- 切换本身**不调模型、不派发工具**——只返回 `recovery_status()` + 「已切换，未启动操作」。

### 6. 恢复、续做与仅预览（M6.4 + 综合验收）

- **恢复** `resume_session`（core.py:2957）：重新拿锁 → owner 换新 → `_resume_boundary=True` → 读库 `load_history` → 用当前 `build_system_prompt` 重建 system（不改写旧历史）→ `recovery_status()` 打印给用户。**不自动派发**；旧批准不随历史恢复。
- **仅预览** `preview`：存在 `foreground_tasks.preview` / `suspended_tasks.preview`。三层拦截：
  1. 模型工具目录只留 `PREVIEW_TOOLS = {read_file, lookup_context}`（core.py:1064；session_store.py:304）；
  2. 批内出现非只读工具 → `_finish_preview` 整批不执行，另要纯文本交付（core.py:1744）；
  3. 登记层 `prepare_attempt` 再次拒绝非 `PREVIEW_TOOLS`（session_store.py:1087）。
  自动批准（autopilot）也不能绕过。`/task preview on|off [编号]` 改开关会 `revision+1`。
- **返回时的文件复核**（`_review_files` core.py:1792）：任务记录过版本回执（`task_files`：最近一次文本读取/原子写入/编辑的**内容摘要**）的文件，在恢复/切换/`/recovery` 时本地重算摘要比对，变化/消失/无法核实（UNC 或 >16MiB）都标出来；不把文件正文塞进请求。显式任务**第一次 chat 时**的 `_stale_target`（core.py:1809）在 `write_file`/`edit_file`/`terminal` 派发前再对**任务所有已跟踪文件**比一次版本，变了就 `_block_batch` 整批不执行。`/task independent <输出路径>` 声明「下一轮首次写入的路径与当前变化无关」，只在**同任务、同修订、下一轮首次写入/编辑的目标匹配**时豁免——首次别的写入或 terminal 也会消耗掉它，且不豁免已变化的目标本身（core.py:1934-1946）。
- **活动回执** `activity_report`（core.py:2110）→ `task_context.describe_activity`：只从当前快照里仍存在的结构化观察（`_meta.observation`）生成「本轮/本会话做过什么、读到的版本变没变」，不含命令是否成功的推断（文本明确「命令返回不证明外部效果」）。

### 7. 派发前把关与未决尝试（M6.1 的核心）

`_dispatch_recorded`（core.py:2071） + `SessionStore.prepare_attempt`（session_store.py:1074）是**唯一派发入口**：

- 先在**同一个 `BEGIN IMMEDIATE` 事务**里做资格检查并插入 `runtime_attempts(status='pending')`：控制 `ready`、`task_ref` 一致、预览态工具受限、本会话无别的 pending；**跨会话**：任何非只读工具的 pending，若对方的 `resource_key` 未知/相同，则抛 `PendingAttemptError`（另一会话的错误消息里带 `resume <会话编号>`，但不发给模型）。只读工具集合写死为 `{lookup_context, read_file, read_image, web_search, web_extract}`。
- `resource_key` 是**目标文件指纹**（`_write_resource` core.py:2047）：只有 `write_file`/`edit_file` 有（按 `workspace.resolve`/`write_target` 算，含计划文件重定向）；`terminal` 等一律 None → 保守视为可能写任何资源（会阻塞其他会话的任何写入，也会被其他会话的未知写入阻塞）。
- 执行完：`record_late_receipt` 把迟到回执写回原 attempt（只补自己的，不改限制/历史）；正常完成通过 `save_history(..., settled=[...])` 与历史一起把 pending 行删掉（同事务）。
- 出现 `UncertainResult`（工具异常、结果未知）或中断在运行中 → attempt 保持 pending，会话进入「有未决操作、工具停用」直到用户用 `/recovery` 看、`/resolve <编号>` 确认（`acknowledge_attempt`, session_store.py:1114）。
- `/activity` 看已有回执与范围（`activity_report`）；`/recovery` 看版本与未决（`recovery_status`, core.py:2006）；`/pause` `/cancel` `/continue` 走 `set_control`，都**不调用模型、不自动重做**。
- **保证范围**（M6.1/M6.4 的边界）：只覆盖同库、经此派发入口的本地文件工具；终端命令不解析，可能误阻塞；外部服务、多别名路径、其他数据库不能协调；「工具返回」≠「外部效果已核实」。

### 8. 会话内隔离与上下文范围（P1~P5 的落点，简）

- 普通会话：可跨会话长期回忆（`memory_subsystem` 召回 → `_inject_memories`）；`lookup_context` 可用 `source=memory/history/activity/current/widen`，每轮上限 `MAX_CALLS=3`、正文 `MAX_CHARS=2400`、查询 `MAX_QUERY=120`（context_lookup.py:10-12）。
- **显式任务**（有前台任务时）：全局记忆/教训/跨会话历史的**自动**读写被暂停（`_chat_impl` 里 `not self._active_task_id` 条件），`lookup_context` 只允许 `source=activity`（`tools_for_request(isolated=True)`；`Lookup.lookup` 里 `_active_task_id` 时非 activity 返回 `scope_restricted`）。补查只查本任务活动。`/task clear` 后恢复普通检索。
- `task_context.needs` 仍是**旧的问句正则**（`activity/memory/lessons/history/temporary` 五个开关）——R2.6 建议逐步退出它，`P5` 暂缓切换；现状保留为对照基线。
- 不能隔离：绝对路径、外部服务、手动管理命令（`/search` 等）、跨目录访问。

### 9. 输入与确认（M3 落点）

- 忙时监听：`input_source.ListenerSource` 包一层 `BusyInput`；Windows 下 `WindowsConsoleKeys` 直接读控制台事件（修掉中文输入 key-up/无字符事件被吞的 bug，见 [CD 复核](live-trials/CD-review-20261221.md)）。终端长命令通过 `terminal.set_interrupt_probe(self._input_source.poll)` 每 50ms 回调。
- 确认（`_make_confirm`, core.py:3256）：autopilot 自动 `"y"`（但仍打印）；非 autopilot 走输入层，这些输入可做 `/p`（抛 `InterruptSignal(phase="before")`）、`/status`、`/pause`、`/cancel`；其余正文当**转向**（`InterruptSignal(phase="before", revision=raw)`）——不当对原参数的授权。
- 中断的三种阶段：`before`（未执行，占位）/ `running`（已启动、结果未知）/ 工具运行中。`tools/registry.py` 的 `FileReceipt` / `ReadReceipt` / `UncertainResult` 是观察结构化的来源。

### 10. 一张图

```text
main.py REPL ──/task,/resume,/recovery,/activity,/inbox,/pause,/cancel,/continue,/status──▶ core.py
   │ 普通输入
   ▼
DummyAgent.chat ──_ensure_session──▶ SessionStore(runtime_snapshot: state/owner/task/ref/pending)
   │  _turn_id / Lookup / busy.begin
   ▼
_chat_impl ──循环(≤100)──────────────────────────────────────────────┐
   │ 注入 → 用户消息落库                                             │
   │ _build_request(副本: resume/修订/pending/补查/任务前缀)         │
   │ LLM ──无tool_calls──▶ 收尾(情况说明/计划对照) → 文本 → 记忆抽取   │
   │  └─有tool_calls→ 预览检查 → 截断检查 → 逐个 tool_call:           │
   │        before_dispatch(忙时) → arg_guard → _stale_target(版本)   │
   │        → _dispatch_recorded → prepare_attempt(资格+pending登记)  │
   │            → tools.dispatch → 回执/UncertainResult              │
   │        → 检查点A/B 消费 /p → _apply_busy_notes → 修订 continue   │
   │  /p(无转向) → _backfill → 闭合 → INTERRUPTED_TEXT ─────────────┤
   └─────────────────────────────────────────────────────────────────┘
finally: busy.finish → _settle_history(补配对+落库+settled清pending) → 清理
```

---

## 三　边界与已知未测（别把「已接入」读成「已验证」）

1. **单进程、单前台**：不支持同一会话多窗口并行（锁会拦），不支持并行工具调度，不支持跨会话任务接管（二期）；切换时原无归属对话另存 `suspended_tasks`（status=`unassigned`，无查看入口）。
2. **强杀**：`_settle_history` 只在正常/异常退出路径 `finally` 里跑；进程被强杀时最后一步靠不会执行——留给 `resume_session` 的 `_repair_history` 补救，未验证强杀切换。R0.4/R2.2 的 V13 等仍是未验收分支。
3. **真实模型行为**：综合验收用脚本模型（明确指定工具与内容），不证明真实模型会主动重读变化的材料；A/B/C/D 试用只覆盖到各自报告，预览拒绝分支在线未触发（见 AB 复核）。
4. **记忆写侧**：条件超 200 字符被截断（`memory.py`）、同类型误替换、归档旁路（抽取请求仍可能带归档正文）在 `M6-route-review`/`review-20261220` 标注为未解决，不是 runtime 能修的。
5. **文件复核范围**：只覆盖有版本回执的本地路径；跳过 UNC 与 >16MiB；不建立跨文件依赖图（读 X 写 Y，Y 没变不能证明 X 的验证仍有效）；最后检查与提交间仍可能被外部改动。
6. **收件箱与忙时补充**：只在进程内存，退出即失；忙时中文输入提交的修复在 Windows 真终端用替身测过，pywinpty 缺失时测试整组跳过。

---

## 四　复核入口（离线，零付费 API）

在仓库根目录（Windows PowerShell）：

```powershell
python -X utf8 -m pytest tests/test_runtime_m6.py tests/test_runtime_recovery.py tests/test_busy_control.py -q -rx
python -X utf8 -m pytest tests/test_task_goal.py tests/test_task_switch.py tests/test_task_lifecycle.py tests/test_task_recovery.py tests/test_continuity_acceptance.py -q
python -X utf8 -m pytest tests/test_runtime_m6.py --runxfail -q   # 刻意呈现 5 个仍标 xfail 的普通会话共享对照
```

文档/脚本路径相关（本次整理动过）：`tests/test_context_p5.py`、`tests/test_context_contract.py`、`tests/test_context_delivery_study.py` 以及 `scripts/context_*.py` 里的 `docs/08-runtime/...` 常量已同步到新子目录。

**最后更新**：2026-12-21（目录整理同日）。
