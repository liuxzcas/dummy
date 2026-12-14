# Dummy Agent 系统需求规格说明书（System Requirements Specification）

> **文档基线**：`main`（`3247cad`，2026-12-14 更新后基线）  
> **适用范围**：单机多平台（主开发与验证平台为 Windows 11 + Git Bash，兼容 Linux/macOS）个人助理型 AI Agent 系统。  
> **关联文档**：[设计总文档](./design-zh.html) · [模块指南（MG）](./module-guide.md) · [模块接口规格（MIS）](./module-interface-specification.md)

---

## 1. 引言

### 1.1 目的与定位
Dummy Agent 旨在实现一个兼具**工程教学透明度**与**日常可用性**的个人助理 Agent：
1. 完整呈现从输入接入、上下文组装、工具执行、记忆检索到自主学习的端到端工程实践；
2. 面向本地文件操作、Shell 命令执行、网页检索、多模态读图与跨会话任务延续提供可靠支持。

### 1.2 核心设计公理（判断权归属）
经过 Phase 4 架构反转后，系统所有需求均服从以下职责划分：
- **协议合法性归代码**：消息配对（`assistant.tool_calls` ↔ `tool`）、JSON 参数完整性、SQLite 事务与索引一致性由确定性代码强制保证；
- **危险操作确认归人**：写项目外文件、覆盖已有文件、执行终端命令（非 `autopilot` 模式）必须由用户显式确认，或通过 `/p` / `Ctrl+C` 随时中断；
- **语义判断归模型**：规划步骤、工具重试、结果是否满足需求由模型自主判断；代码只提供客观事实账本，不再替模型否决结论。

---

## 2. 系统环境与外部边界

| 边界类型 | 约束与约定 |
|---|---|
| **运行环境** | Python 3.11+；Windows 下通过绝对路径定位 Git Bash（`DUMMY_BASH_PATH` 或 `C:\Program Files\Git\bin\bash.exe`）及配套 `cygpath.exe` |
| **LLM 后端** | OpenAI Chat Completions 兼容协议（`DUMMY_API` / `DUMMY_AGENT_BASE_URL` / `DUMMY_MODEL` / `.env`） |
| **网络搜索后端** | Tavily Search API（`TAVILY_API_KEY`）及直接 HTTP 正文提取 |
| **本地持久化** | SQLite 数据库（会话、消息、工具归档、记忆、教训、FTS5 索引、会话锁）；`garage/` 临时工作区；`skills/` 技能目录；`logs/` JSONL 运行日志 |

---

## 3. 功能需求（Functional Requirements）

### FR-1 核心对话与工具调用循环
- **FR-1.1 同步对话循环**：接收用户输入后，按固定前缀稳定顺序组装 system prompt，驱动多轮 `LLM -> tool_calls -> tool -> LLM` 循环直至模型产出最终文本或达到轮次预算上限。
- **FR-1.2 历史结构单点收口**：在异常退出、中断、崩溃恢复时，通过纯函数 `repair_tool_pairing()` 与 `close_interrupted_tool_sequence()` 保证发往 LLM 的历史严格满足 OpenAI tool_calls 配对协议。
- **FR-1.3 中断语义**：支持运行期输入 `/p` 与 `Ctrl+C` 中断当前工具循环；已完成的工具结果必须保留并附带中断旁注，未执行的工具不得产生副作用。
- **FR-1.4 自律模式（Autopilot）**：以启动参数 `--autopilot` 开启时跳过常规确认门，但保留轮末工作区变更汇报与 `/p` 急停能力。
- **FR-1.5 输出截断防护**：当 LLM 响应的 `finish_reason ∈ {length, max_tokens}`（撞到输出上限被截断）时，**整批 `tool_calls` 均不执行** —— 响应级信号证明不了切在哪条参数里，按最保守处理：每条 `tool_call` 补一条 `tool` 消息（配对必须完整，否则下次请求 400）并 `continue`；纯文本截断时跳过记忆抽取。`arg_guard` 的**白名单只控「是否落证据文件」，不控「是否拦」**（`terminal` 原来被白名单整行挡掉、从未受保护）。
  - 〔2026-12-14〕新增本条。此前 SRS 完全没有输出截断需求。
  - 〔2026-12-15〕拦截同时**把残缺参数落盘到 `garage/_partials/`**（`arg_guard.save_partial`，只对 `TOOLS_WITH_PARTIAL` = `write_file`），并在提示里告诉模型路径 —— 原来这一步**从不调 `save_partial`**，连残骸都不存（模型什么都看不到）。截断提示与 `prompt.py` 第 7 条对齐（提到 `edit_file`、去掉「用 terminal 跑脚本生成」、禁止 heredoc 写大文件）。

### FR-2 工具系统与安全边界
- **FR-2.1 工具注册与分发**：统一注册表管理 7 个生产工具（`terminal`、`read_file`、`write_file`、`edit_file`、`read_image`、`web_search`、`web_extract`）及 1 个占位工具（`screenshot`）；统一完成参数校验、超长截断告警（`arg_guard`）、结果字符串化与超时脱身（`shutdown(wait=False)` 不死等卡死线程）。
  - 〔2026-12-12〕`arg_guard` 的截断判定改为**看解析策略**：标准 `json`/`json5` 解析成功即视为结构完整、直接放行；只有正则兜底路径才用启发式（数引号/花括号）。修复前启发式会把正文含不配平花括号的**合法参数**判成截断（实测 12 场景 3 误判），导致工具不执行、文件不落盘。
- **FR-2.2 终端执行（`terminal`）**：精确中止超时命令并连带强杀后代进程树（`tools/tasks.py`）；通过异步管道 `read1()` 保留超时前部分输出；按进程隔离的会话级 `cwd` 持久化（`dummy-terminal-cwd-<pid>.txt`）与删目录自愈；自动处理 MSYS `/tmp` 与盘符路径映射。
- **FR-2.3 文件读写与多模态**：`read_file` 支持分页、UTF-8/GBK/BOM 自动探测与乱码提示，以及 `.docx` / `.pdf` 结构化读取；`write_file` 支持覆盖/追加/行级编辑、原子写入（`.tmp` + rename）、Diff 预览与项目外路径确认；`read_image` 将图片落盘至 `garage/_img/`，消息入库时剥离 base64 数据以免数据库膨胀。
  - 〔2026-12-15〕新增 **`edit_file(path, old_string, new_string)`** —— 按**内容**定位替换（要求 `old_string` 在文件里恰好出现一次）。"改已有文件优先用 `edit_file`"，`write_file(overwrite)` 只用于新建或整文件覆盖。为什么：`write_file(overwrite)` 改一行也要重写整个文件 → 输出撞上限（12-03 实截断：11,733 字符）；`write_file(mode="line")` 要数绝对行号（模型不擅长，742 次调用里 "行号越界" 16 次）。`edit_file` 只传两个小串。
  - 〔2026-12-15〕`edit_file` 的**编码与两条边界**：读用 `_try_decode`（BOM / UTF-16 BOM / GBK）、**写回沿用原编码与换行风格**（防把 GBK 改坏）；`old_string == new_string` → 直接 `[跳过] 文件内容无变化`；目标文件是非 utf-8 编码而 `new_string` 带了它表示不了的字符（如 emoji）→ 报可读错误、清 `.hermes-tmp`，**文件不被改坏**。`write_file` 的三个 mode 同步改用 `_read_existing()`（同一个 `UnicodeDecodeError` 坑）。
  - 〔2026-12-15〕`edit_file` 的**改动也要进 `TurnContext.changed`**（原来 `note_tool_result` 只认 `write_file` → 收尾对照漏掉）；`tool_guardrails` 的 `MUTATING_TOOLS` 同步加上 `edit_file`。
  - 〔2026-12-12〕"项目外路径确认"的**判定依据已修正**：项目根改为从模块位置推导（`workspace.PROJECT_ROOT`），不再取进程 cwd；归属判断改用补分隔符比较（`workspace.is_inside_project()`），不再用字符串前缀。修复前同前缀兄弟目录（`dummy_old` / `dummy2` / `dummyX`）会被误判为项目内而跳过确认。
- **FR-2.4 循环护栏观察**：`ToolCallGuardrailController` 按轮统计重复调用与连续错误，仅向工具结果追加引导提示，不越权阻断模型决策。
  - 〔2026-12-13〕删去原文末尾的「（硬停条件除外）」—— 护栏 `action` 只有 `allow` / `report` 两种，无任何硬停路径（`tool_guardrails.py:149-171`）。原表述让人以为还留着一个阻断开关。

### FR-3 上下文压缩与会话持久化
- **FR-3.1 两级压缩（L1/L2）**：工具输出超长时触发 L1 折叠并将完整原文归档至 `tool_result_archive`；历史 token 逼近模型窗口阈值时触发 L2 LLM 增量摘要，保留近期窗口原文并记录压缩事件日志。
- **FR-3.2 多进程安全存储**：SQLite 写操作使用 `BEGIN IMMEDIATE` 与 `busy_timeout`，提供按进程标识的会话锁与启动期遗留锁清理（`stale_locks.py`）。
- **FR-3.3 生命周期归档**：`retention.py` 提供按时长与体积规划、导出归档及清理过期归档能力；`/archive`（预览）/ `/archive apply`（确认后执行）命令接入。
  - 〔2026-12-14〕原文写「CLI 接入待排期」—— 已接（`main.py` 的 `/archive` 命令）。

### FR-4 全文检索与跨会话记忆
- **FR-4.1 双表全文检索（FTS5）**：`fts_en` 使用 `porter` 词干索引英文与标识符；`fts_zh` 使用 `jieba` 词级分词（`text_tokenize.py`）配合 `porter` 索引中文，并在返回 snippet 时按非空格字符偏移回表（限定 `session_id`）还原无分词空格原文。
  - 〔2026-12-14〕**英文标识符 dual 输出**：`tokenize()` 对英文段同时输出「原文 + 驼峰拆开副本」（`HiberbootEnabled Hiberboot Enabled`）—— `porter` 分词器只把非字母数字当分隔符，下划线/连字符能切（`read_file` / `YL-R1B` 本就能子词查），**驼峰切不开**（`HiberbootEnabled` 整体一个 token）。`search()` 的英文片段因此**两张表都查**（`fts_en` 原文保精确短语、`fts_zh` 存 dual 补子词），并集去重。实测子词 R@5 0.373 → 0.700，完整标识符不退化（0.893 → 0.897）。**数字不拆**（拆了 `YL-R1B` 会成 `YL-R 1 B`）。
- **FR-4.2 增量同步与自愈**：`save_history`、`archive_tool_results`、记忆与教训 CRUD 在同事务内增量更新 FTS 与源表行数快照，进程首次检索校验一致性并在异常时全量重建；符号或非法语法查询安全降级返回空列表。
- **FR-4.3 跨会话记忆注入**：对话结束旁路抽取事实（带 `user_said` / `model_inferred` / `unknown` 来源标记）并去重/冲突更新；每轮注入经三道闸门（相关性 / 结构化置信度 / 近似重复）与字符预算上限筛选，记忆未命中时以历史消息 FTS 检索兜底。

### FR-5 自主学习与自我改进
- **FR-5.1 技能系统**：扫描 `skills/<name>/SKILL.md`，在 system prompt 中渐进式注入轻量索引，支持元数据校验、前置依赖检查及元技能创建。
- **FR-5.2 错误学习（Lessons）**：捕获用户显式纠正与工具报错，旁路生成含适用条件（`applies_when`）的规则；按需检索注入（≤5 条），支持 `pending` → `verified`（手动确认或检索命中自动晋升）与 `retired` 退役。
- **FR-5.3 自我改进闭环（`/improve`）**：基于工具错误率统计生成改动提案，经用户批准与三层目录分区检查后传入原文件完整源码改写，并通过语法、包路径导入、全量非手动 pytest 与启动门四级验证，任一失败自动回退。

### FR-6 主动规划、交互与人机界面
- **FR-6.1 计划与证据账本**：支持 `write_file(plan=True)` / `read_file(plan=True)` 在 `garage/_plan_<sid8>.md` 维护结构化计划；`TurnContext` 记录本轮工具执行与文件校验事实，并在收尾时将计划与事实对照摆回模型上下文。
- **FR-6.2 推断检查点模式**：检测到计划中的 `[推断]` 条目时，按运行时模式（Mode A 标注不阻塞 / Mode B 标注并暂停确认）提醒用户。
- **FR-6.3 输入输出分层**：`input_layer` 支持多行粘贴、文件拖入探测与 `prompt_toolkit` / 标准输入降级；`UI` 通过 `PlainRenderer` / `LineRenderer` / `SilentRenderer` 与终端配色模块实现线程安全渲染与测试静默捕获。

### FR-7 CLI 命令与可观测性
- **FR-7.1 交互指令**：支持 `/help`、`/sessions [del <id>]`、`/resume [id]`、`/reset`、`/history [del <n>]`、`/search <query>`、`/memories`、`/lessons`、`/skills`、`/tools`、`/improve`、`/workspace`、`/mode a|b`、`/archive [apply]` 与 `/quit`（`/exit` `/q` 别名）。（`--autopilot` 是启动参数不是命令。）
  - 〔2026-12-14〕删掉原文列出的 `/autopilot`、`/usage`、`/clear` —— 三者都不是斜杠命令（`--autopilot` 是 `sys.argv` 启动参数）；并补上 `/archive`、`/history`、`/tools`、`/reset` 四个实际存在的。
  - 〔2026-12-14〕`/archive` 走「计划 → 确认 → 执行」三段式：`/archive` 只出计划（dry-run），`/archive apply` 才执行且必须先经 `y/N` 确认。修复前 `apply` 在确认**之前**就执行了（纯函数从 `user_input` 里自己猜出 `"apply"`），选 N 时提示「什么都没改」是假话。
- **FR-7.2 可观测输出**：统计并展示输入 token、Prompt Cache 命中 token、输出 token、轮次与压缩/改进 JSONL 日志。

---

## 4. 非功能需求（Non-Functional Requirements）

| 编号 | 类别 | 需求描述与验收标准 |
|---|---|---|
| **NFR-1** | **Prompt Cache 稳定性** | System prompt 必须严格遵循“静态在前（`cwd -> workspace -> skills`）、动态在后（`memories -> lessons`）、跨天日期（`今天是`）最后”的顺序；采用分段起止替换（`_inject_section`），同天多轮且记忆未变时 system 消息逐字节不变。 |
| **NFR-2** | **实时响应与资源回收** | 工具线程池超时后主线程立即返回（不得在 `shutdown(wait=True)` 上阻塞）；所有外部子进程超时/中断后必须连带子进程树清理；SQLite 读写连接必须 `try/finally` 关闭。 |
| **NFR-3** | **跨平台与编码鲁棒性** | 正确处理 Windows GBK/UTF-8 BOM、MSYS/Windows 路径混用、无 `readline` 时不输出 `\001/\002` 控制字符；无 `jieba` 或无 `cygpath` 时优雅降级不崩溃。 |
| **NFR-4** | **可测试性与门禁** | 测试集按 `fast` / `core` / `slow` / `timing` 分组（`pytest.ini`）；`tests/`（排除 `tests/manual`）在零真实 LLM API 费用下可全自动回归（当前基线 1000+ 用例全绿，支持 `xdist` 并行排除 `timing`）。 |
| **NFR-5** | **向后兼容与可回退** | 历史 SQLite 库自动幂等迁移新增列与重建旧版 `trigram` 虚表；代码改动与教训策略均坚持“可回退优先于强约束”。 |

---

## 5. 需求范围外（规划中特性）
以下能力位于 [路线图](./roadmap.md) 规划阶段，**不作为当前基线验收项**：Cron 定时调度、多平台 Gateway、Sub-agent 并行委派、独立 Plugin 插件机制、流式输出（Streaming）、Windows `.exe` 打包与远程更新、`ux-intent-and-session-summary-design.md` 中的确认 `intent` 与会话异步摘要。
