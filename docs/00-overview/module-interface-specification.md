# Dummy Agent 模块接口规格说明书（Module Interface Specification, MIS）

> **文档基线**：`main`（`568e7a6`）  
> **约定**：本规格基于当前源码 `inspect.signature` 与 AST 实测核对，统一采用表格形式记录各层导出类/函数精确签名、数据结构字段、持久化 Schema、状态不变量、前置/后置条件与异常降级语义。  
> **关联文档**：[系统需求规格（SRS）](./system-requirements.md) · [模块指南（MG）](./module-guide.md)（含**模块间数据流 Block Diagram**、**复杂 Session 时序图**及**全量 36 模块双向依赖矩阵**）

---

## 1. 核心编排与上下文接口（M2）

### 1.1 `core.DummyAgent`

- **构造签名**：
  `DummyAgent(llm_client: LLMClient, tool_registry: ToolRegistry, system_prompt: str | None = None, session_store: SessionStore | None = None, log_dir: str | None = None)`
- **核心状态变量与不变量**：
  - `history: list[dict[str, Any]]`：非空且 `history[0]` 恒为 `{"role": "system", "content": str}`。`system` 内各注入段严格以 `\n\n` 分隔、段内仅用 `\n`，固定顺序为：静态提示词 → `cwd` → `workspace` → `## 可用技能` → `已知事实(记忆):` → `相关历史记录:` → `已知教训(规则):` → `当前时间:`。
  - `current_session_id: str | None`：首次进入 `chat()` 时若配置了 `session_store` 则懒创建并持有锁；`reset()` 后清零并释放锁。
  - **配对不变量**：每次调用 `llm_client.chat()` 前及每次落盘 `save_history()` 前，`history` 必须满足 `assistant(tool_calls)` 与 `tool(tool_call_id)` 严密配对。
- **`chat()` 单轮状态流转**：

```mermaid
stateDiagram-v2
    [*] --> TurnInit: "chat(user_input)"
    TurnInit --> AssembleSystem: "重置护栏/TurnContext + 检查计划门"
    AssembleSystem --> CallLLM: "repair_tool_pairing()"
    CallLLM --> BatchBlocked: "finish_reason ∈ {length, max_tokens}"
    BatchBlocked --> CallLLM: "整批不执行：每条 tool_call 补 tool 消息 + continue"
    CallLLM --> DispatchTools: "收到 tool_calls（未截断）"
    DispatchTools --> Interrupted: "InterruptSignal / InputSource /p"
    Interrupted --> CallLLM: "带 /p 新指令原地继续"
    Interrupted --> PersistAndExit: "纯打断：close_interrupted_tool_sequence()"
    DispatchTools --> CompressCheck: "全部 tool_calls 完成"
    CompressCheck --> CallLLM: "L1折叠 / L2摘要归档后继续"
    CallLLM --> FinalizeTurn: "无 tool_calls（模型给出答复）"
    FinalizeTurn --> PersistAndExit: "收尾对照 + 记忆/教训旁路抽取 + save_history"
    PersistAndExit --> [*]
```

- **导出方法**：

| 方法 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `chat` | `(self, user_input: str) -> str` | **前置**：`user_input` 为用户指令。<br>**执行流程**：① 每轮调用 `guardrails.reset_for_turn()`、`turn_context.reset_for_turn()`、`arg_guard.reset_streak()`；② 按固定顺序幂等刷新 `history[0]` 各段；③ 若 `turn_context.plan_gate_pending()` 非空，注入开工计划提醒；④ 迭代调用 `llm.chat()`：若 `finish_reason ∈ {length, max_tokens}`（响应被输出上限截断），**整批 tool_calls 均不执行**、每条补一条 `tool` 消息并 `continue`（响应级信号证明不了切在哪条参数里，故按最保守处理）；未截断时才逐条执行，执行前若参数走正则兜底则经 `arg_guard.guard()` 另判一次结构完整性；调用工具前经 `guardrails.build_report()` 评估，执行后由 `guardrails.after_call()` 与 `turn_context.note_tool_result()` 记录；工具报错时（每轮至多 `MAX_TOOL_ERROR_REFLECTIONS_PER_TURN=1` 次）旁路生成 `pending` 教训；⑤ 轮询 `InputSource` 或捕获 `InterruptSignal`，中断时调用 `close_interrupted_tool_sequence()` 封口并返回 `session_store.INTERRUPTED_TEXT`（若含 `/p <指令>` 则原地带新指令继续）；⑥ 上下文达到 `compressor.should_compress()` 阈值时执行 L1/L2 压缩并调用 `store.archive_tool_results()`；⑦ 收尾调用 `MemoryExtractor.extract_from_history()`、纠错教训抽取、`cleanup_files(take_round_files())` 并持久化 `save_history()`。<br>**异常**：API/网络异常时确保已配对修复后仍可安全落盘。 |
| `resume_session` | `(self, session_id: str) -> bool` | 加载指定会话历史：调用 `_clean_history_controls()` 剥离残留 `\x1b` 控制序列，调用 `repair_tool_pairing()` 自愈残缺配对；若配置了锁且被存活进程占用返回 `False`；同步更新 `workspace.set_plan_session(session_id)`。 |
| `resume_last_session` | `(self) -> bool` | 查询 `store.get_latest_session_id()` 并委托 `resume_session()`；无历史会话返回 `False`。 |
| `run_improvement` | `(self, tool_name: str) -> dict` | 读取 `tool_registry.get_tool_stats()` 校验错误阈值 → 调 `self_improve.generate_proposal()` 生成只读提案 → 展示提案并请求用户确认 → 备份 `.bak` 并调 `_generate_new_content()` 改写 → 执行 `verify_change()` 四级门链 → 失败则 `rollback_file()` 并写教训；全程写入 `logs/self-improve.jsonl`。返回 `{"status": "no_data" \| "rejected" \| "blocked" \| "applied" \| "reverted", ...}`。 |
| `get_history` | `(self) -> list[dict]` | 返回当前对话 `history` 列表。 |
| `reset` | `(self) -> None` | 保留 `history[0]` 重置对话，清空 `current_session_id` 并释放原锁、重置护栏与 `TurnContext`。 |
| `format_usage_line` | `(self) -> str` | 返回含累计 `prompt_tokens`、`completion_tokens`、`cached_tokens` 及缓存命中百分比的格式化单行。 |

### 1.2 `llm`

- **类构造**：`LLMClient(api_key: str, base_url: str = 'https://api.deepseek.com', model: str = 'deepseek-chat')`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `LLMClient.chat` | `(self, messages: list, tools: list \| None = None, temperature: float = 0.7, max_tokens: int = 8192) -> Any` | 同步调用 `openai.OpenAI` `chat.completions.create(...)`；记录最近一次 `usage` 与 `reasoning_content`。网络或协议异常直接向上抛出。 |
| `LLMClient.get_model_name` | `(self) -> str` | 返回当前实例绑定的 `self.model` 字符串。 |
| `message_content` | `(resp) -> str` | 安全提取 `resp.choices[0].message.content`，空值或 `None` 时返回 `""`。 |
| `extract_cached_tokens` | `(usage) -> int` | 兼容读取 OpenAI `usage.prompt_tokens_details.cached_tokens` 与 DeepSeek `usage.prompt_cache_hit_tokens`，缺省返回 `0`。 |
| `resolve_window_tokens` | `(model: str \| None, default: int = 128000) -> int` | 按精确/子串表 `MODEL_WINDOWS`（如 `qwen2.5:0.5b`→`32768`、`claude-*`→`200000`）匹配窗口大小，未命中返回 `default`。 |
| `is_local_endpoint` | `(base_url: str \| None) -> bool` | 判断 URL 主机是否为 `localhost`、`127.0.0.1`、`0.0.0.0` 或内网保留段（`10.*` / `192.168.*` / `172.16-31.*`）。 |

### 1.3 `prompt`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `build_system_prompt` | `(tool_names: list[str]) -> str` | 基于 `SYSTEM_PROMPT_TEMPLATE`、注册工具清单与 `_describe_os()` 生成静态系统提示词。**不变量**：同一运行环境内多次调用逐字节一致，严禁包含分钟级时间或动态会话状态。 |

### 1.4 `turn_context`

- **数据结构**：
  - `RunRecord(tool: str, summary: str, outcome: str, report: str | None = None)`
  - `TurnContext(changed: list[str] = [], runs: list[RunRecord] = [], enabled: bool = True, session_id: str | None = None)`（单轮上限 `MAX_RUNS=12`，单条摘要截断 `MAX_DIGEST=160` 字符）

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `RunRecord.render` | `(self) -> str` | 将单条工具执行摘要与结果格式化为单行观察文本。 |
| `TurnContext.from_env` | `(cls, ...) -> TurnContext` | 从环境变量读取开关并构造实例（类方法）。 |
| `TurnContext.reset_for_turn` | `(self) -> None` | 每轮开始前清空 `changed` 与 `runs`。 |
| `TurnContext.note_tool_result` | `(self, tool_name: str, args: dict[str, Any] \| None, result: str \| None) -> None` | 记录本轮客观发生的文件读写、`terminal` 命令执行与校验结果（只记事实，不做主观裁决）。<br>**〔2026-12-15〕** `write_file` **和 `edit_file`** 的 `path` 都记入 `self.changed`（原来只认 `write_file` → `edit_file` 改的文件不进收尾对照）；`what` 按工具说「写入 X」/「修改 X」。 |
| `TurnContext.plan_gate_pending` | `(self) -> list[str] \| None` | 检查当前会话计划文件是否存在未决 `[推断]` 前提；无未决返回 `None`。 |
| `TurnContext.plan_state` | `(self) -> dict \| None` | 解析当前计划文件的目标、读到事实、推断、步骤与已完成项，返回结构化字典；无计划文件返回 `None`。 |
| `TurnContext.build_plan_context` | `(self) -> str \| None` | 生成开工计划提醒文本；无激活计划或已完备时返回 `None`。 |
| `TurnContext.build_stop_context` | `(self) -> str \| None` | 汇总本轮 `changed` / `runs` 与计划完成情况对照表，供收尾前核验。 |
| `plan_filename` | `(session_id: str \| None) -> str` | 有 `session_id` 返回 `_plan_<id[:8]>.md`，否则 `_plan.md`。 |
| `plan_path` | `(session_id: str \| None) -> str` | 返回 `workspace.GARAGE_DIR` 下对应的计划文件绝对路径。 |
| `find_plan_file` | `(session_id: str \| None) -> str \| None` | 优先查找会话专属计划文件，兼容回退旧 `_plan.md`，均不存在返回 `None`。 |
| `parse_plan_steps` | `(text: str) -> list[dict]` | 解析 `## 步骤` 下的任务行、勾选状态及验真判据。 |
| `parse_plan_done` | `(text: str) -> list[str]` | 解析 `## 完成情况`/`## 已完成` 章节与带 `✅`/`☑`/`[x]`/`✔`/`~~` 标记条目。 |
| `parse_plan_premises` | `(text: str) -> list[str]` | 解析 `## 读到的` 与 `## 推断` 章节下的全部前提条目。 |
| `parse_plan_inferences` | `(text: str) -> list[str]` | 专用于提取 `## 推断`/`## 假设`/`## 待确认` 章节下的未实证推断列表。 |
| `criterion_kind` | `(step_line: str) -> str` | 识别步骤行判据前缀，返回 `'cmd'`（`命令:`）、`'num'`（`量:`）、`'count'`（`计数:`）或 `'unknown'`。 |
| `plan_gate_pending` | `(session_id: str \| None) -> list[str] \| None` | 模块级纯函数版未决 `[推断]` 检查接口。 |

### 1.5 `interaction_mode`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `get` | `() -> str` | 返回当前全局交互模式：`'a'`（标注不阻塞）或 `'b'`（未确认推断阻塞）。 |
| `is_blocking` | `() -> bool` | 等价于 `get() == 'b'`。 |
| `normalise` | `(raw: str \| None) -> str \| None` | 归一化大小写与别名输入，无效输入返回 `None`。 |
| `set` | `(mode: str, *, source: str = 'unknown') -> bool` | 校验并切换模式；仅当合法且发生实质变更时触发全部订阅回调并返回 `True`。 |
| `subscribe` | `(cb: Callable[[str], None]) -> Callable[[], None]` | 注册模式变更监听器，返回无参取消订阅闭包。 |
| `label` | `(mode: str \| None = None) -> str` | 返回人类可读的模式标签说明（缺省取当前模式）。 |
| `describe` | `() -> str` | 返回供命令/提示展示的完整模式说明文本。 |

---

## 2. 安全护栏与参数防护接口（M3）

### 2.1 `tool_guardrails`

- **数据结构**：
  - `GuardrailConfig(reports_enabled: bool = True, exact_failure_report_after: int = 6, no_progress_report_after: int = 6, idempotent_tools: frozenset[str] = {'read_file','web_search','web_extract'}, mutating_tools: frozenset[str] = {'terminal','write_file','edit_file'})`
  - `ToolCallSignature(tool_name: str, args_hash: str)`
  - `GuardrailDecision(action: str = 'allow', code: str = 'allow', message: str = '', tool_name: str = '', count: int = 0, signature: ToolCallSignature | None = None)`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `GuardrailConfig.from_env` | `(cls) -> GuardrailConfig` | 从环境变量读取护栏开关与阈值构建配置实例。 |
| `ToolCallSignature.from_call` | `(cls, tool_name: str, args: Mapping[str, Any] \| None) -> ToolCallSignature` | 对归一化参数计算 SHA-256 摘要生成稳定签名。 |
| `GuardrailDecision.allows_execution` | `(self) -> bool` | 判定当前决策是否允许继续调用工具（观察者模式下默认放行）。 |
| `ToolCallGuardrailController.__init__` | `(self, config: GuardrailConfig \| None = None)` | 初始化配置与单轮签名/连错状态表。 |
| `ToolCallGuardrailController.reset_for_turn` | `(self) -> None` | 每轮开始前清零重复计数与连续失败计数，不跨轮连坐。 |
| `ToolCallGuardrailController.after_call` | `(self, tool_name: str, args: Mapping[str, Any] \| None, result: str \| None, *, failed: bool \| None = None) -> GuardrailDecision` | 统计相同签名重复或连续失败次数（`failed=None` 时默认调用 `lessons.is_tool_error()` 判定）；达阈值返回提醒类决策。 |
| `ToolCallGuardrailController.build_report` | `(self, decision: GuardrailDecision, extra_facts: list[str] \| None = None) -> str` | 生成结构化护栏观察报告，供附加到工具结果后引导模型换策略。 |
| `canonical_tool_args` | `(args: Mapping[str, Any] \| None) -> str` | 将参数字典规范化为键有序、空白一致的稳定 JSON 串。 |
| `append_guidance` | `(result: str, report: str) -> str` | 若 `report` 非空则将其安全追加到工具结果末尾。 |

### 2.2 `arg_guard`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `looks_truncated` | `(raw: str) -> bool` | 检查原始工具参数 JSON 串括号平衡与未闭合引号，识别 `max_tokens` 截断。 |
| `save_partial` | `(tool_name: str, raw: str, parsed: dict \| None, missing: list[str] \| None = None) -> str \| None` | 针对 `TOOLS_WITH_PARTIAL={'write_file'}` 提取正文草稿（跳过 `EDGE=200` 边界防误截）存至 `garage/_partial_*.txt`，上限 `MAX_PARTIALS=20` 份并滚动清理旧文件。 |
| `truncation_message` | `(tool_name: str, raw: str, partial_path: str \| None, missing: list[str] \| None = None, streak: int = 1) -> str` | 构造可恢复引导消息；连续截断 `streak >= REPEAT_HINT_THRESHOLD(2)` 时升级强提示要求分段写入。**〔2026-12-15〕**加一条「改已有文件的一小段 → 用 `edit_file`，不用整份重发」（原来只提 `write_file`，与 `prompt.py` 第 7 条不一致）。 |
| `guard` | `(tool_name: str, raw: str, parsed: dict \| None, missing: list[str] \| None = None, parse_strategy: str \| None = None) -> str \| None` | 仅当判定截断时返回引导消息；非截断返回 `None`。**〔2026-12-12〕`parse_strategy` 为 `"json"`/`"json5"` 时直接返回 `None`** —— 解析已成功即结构完整，不再用 `looks_truncated()` 启发式；只有 `"regex"`（正则兜底）或未传（`None`，兼容旧调用）才走启发式判定。**〔2026-12-13〕白名单已解耦**：**是否拦**对所有工具生效（`terminal` 原来被白名单整行挡掉、从未受保护）；**是否落证据文件**才看 `TOOLS_WITH_PARTIAL`。 |
| `note_truncation` | `() -> int` | 递增并返回连续截断计数。**唯一递增入口** —— `guard()` 与 `core.py` 的 `finish_reason` 拦截分支共用它。 |
| `reset_streak` | `() -> None` | 清零连续截断计数器（`chat()` 每轮开头 + 工具成功调用后）。 |

---

## 3. 持久化、压缩与检索接口（M4）

### 3.1 `session_store` 持久化 Schema

| 表 / 虚拟表 | 关键列与约束 | 用途 |
|---|---|---|
| `sessions` | `id TEXT PK`, `created_at`, `updated_at`, `prompt_tokens`, `completion_tokens`, `cached_tokens`, `locked_by TEXT`, `locked_at TEXT` | 会话元数据、累计 token 用量与进程级互斥锁 |
| `messages` | `id PK`, `session_id FK`, `sequence INT`, `role`, `content`, `tool_call_id`, `payload TEXT`, `created_at`；唯一索引 `(session_id, sequence)` | 完整消息历史（含 `payload` 原始结构化 JSON） |
| `tool_result_archive` | `id PK`, `session_id`, `tool_call_id`, `folded_at`, `original_len`, `content`；唯一约束 `(session_id, tool_call_id)` | L1 压缩折叠前的完整工具输出归档 |
| `memories` | `id PK`, `session_id`, `fact`, `category`, `confidence REAL`, `created_at`, `updated_at`, `hits INT`, `source TEXT`；索引 `(category)` | 跨会话长期记忆条目 |
| `lessons` | `id PK`, `session_id`, `lesson`, `category`, `status`（`pending`/`confirmed`/`retired`）, `created_at`, `updated_at`, `hits INT`, `applies_when TEXT`；索引 `(status)` | 纠错与工具报错沉淀教训 |
| `meta` | `k TEXT PK`, `v TEXT` | 存储 FTS 索引版本、脏标记与总数校验快照 |
| `fts_en` / `fts_zh` | `USING fts5(source UNINDEXED, session_id UNINDEXED, seq UNINDEXED, content, tokenize='porter')` | 英文原文与中文 `jieba` 分词双 FTS5 全文索引 |

### 3.2 `session_store` 导出接口

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `repair_tool_pairing` | `(history: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]` | 纯函数，不修改原列表。依次清理孤儿 `tool` 消息、同 `tool_call_id` 重复回复、尾部零回复悬空块、部分缺失补齐 `MISSING_TOOL_REPLY`；幂等返回 `(新历史, 修复计数)`。 |
| `close_interrupted_tool_sequence` | `(history: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]` | 纯函数，为中断退出的最后一批未完成工具调用补齐 `INTERRUPT_CLOSE_TEXT` 占位，返回 `(新历史, 是否有改动)`。 |
| `SessionStore.__init__` | `(self, db_path: str \| None = None)` | 初始化 SQLite 连接路径并执行幂等 Schema 创建与旧表列迁移。 |
| `SessionStore.create_session` | `(self) -> str` | 生成唯一会话 ID 并写入 `sessions` 表。 |
| `SessionStore.list_sessions` | `(self) -> list[dict[str, str \| int]]` | 按 `updated_at` 降序列出会话摘要、消息数与锁状态。 |
| `SessionStore.get_latest_session_id` | `(self) -> str \| None` | 返回最近更新的会话 ID；空库返回 `None`。 |
| `SessionStore.delete_session` | `(self, session_id: str) -> bool` | 删除指定会话及关联消息/归档/FTS 条目；不存在返回 `False`。 |
| `SessionStore.save_history` | `(self, session_id: str, history: list[dict[str, Any]]) -> None` | 单事务内全量更新指定会话 `messages`、刷新 `sessions.updated_at` 并同步增量更新 `fts_en`/`fts_zh`。 |
| `SessionStore.load_history` | `(self, session_id: str) -> list[dict[str, Any]]` | 按 `sequence` 升序反序列化 `payload` 恢复历史列表；无记录返回 `[]`。 |
| `SessionStore.add_usage` | `(self, session_id: str, prompt: int, completion: int, cached: int) -> None` | 原子累加会话级 token 与缓存命中计数。 |
| `SessionStore.get_session_usage` | `(self, session_id: str) -> dict[str, int]` | 返回 `{"prompt_tokens", "completion_tokens", "cached_tokens"}`。 |
| `SessionStore.archive_tool_results` | `(self, session_id: str, items: list[dict[str, Any]]) -> None` | 批量写入或替换 `tool_result_archive` 原文记录。 |
| `SessionStore.get_archived_tool_result` | `(self, session_id: str, tool_call_id: str) -> str \| None` | 按 `(session_id, tool_call_id)` 精确检索归档原文；未命中返回 `None`。 |
| `SessionStore.search` | `(self, query: str, source: str \| None = None, limit: int = 20) -> list[dict[str, Any]]` | 先调 `ensure_search_index()`；中英混合拆段分别查 `fts_en` 与分词后 `OR` 连接的 `fts_zh`，按 `bm25` 升序合并去重；`fts_zh` 命中经 `_restore_snippets()` 回原表取无空格原文（`source=='message'` 联合限定 `session_id` + `sequence`）；捕获 `sqlite3.OperationalError` 返回 `[]`。 |
| `SessionStore.ensure_search_index` | `(self) -> bool` | 同进程首次查询检查 `meta` 脏标记与索引条数一致性，异常时自动触发 `rebuild_search_index()`。**〔2026-12-14〕新增第 4 条判据：`fts_tokenize_version != text_tokenize.TOKENIZE_VERSION`** —— `tokenize()` 切分规则变了但行数没变（原三条判据都检测不到）。改 `tokenize()` 规则时把 `TOKENIZE_VERSION` +1。 |
| `SessionStore.rebuild_search_index` | `(self) -> None` | 清空并全量重建 `fts_en` 与 `fts_zh`，同步清除 `meta` 脏标记并写入 `fts_tokenize_version` 与 `fts_snapshot`。 |
| `SessionStore.mark_index_dirty` | `(self) -> None` | 在数据库写入脏标记并同步重置内存 `_index_checked = False`。 |
| `SessionStore.add_memory` | `(self, session_id: str, fact: str, category: str = 'general', confidence: float = 0.8, replace_id: int \| None = None, source: str = 'unknown') -> int` | 单事务写入或原位替换记忆，并增量同步 `fts_en`/`fts_zh`，返回记忆 ID。 |
| `SessionStore.list_memories` | `(self) -> list[dict[str, Any]]` | 列出全部记忆条目（含 `source`/`confidence`/`hits`/`updated_at`）。 |
| `SessionStore.delete_memory` | `(self, memory_id: int) -> bool` | 删除记忆并同步清理 FTS 索引。 |
| `SessionStore.increment_memory_hits` | `(self, memory_ids: list[int]) -> None` | 批量递增注入命中记忆的 `hits` 计数。 |
| `SessionStore.add_lesson` | `(self, session_id: str, lesson: str, category: str = 'general', applies_when: str = '') -> int` | 单事务新增 `pending` 状态教训并增量同步 FTS 索引，返回教训 ID。 |
| `SessionStore.list_lessons` | `(self, status: str \| None = None, include_retired: bool = False) -> list[dict[str, Any]]` | 按状态过滤教训列表（默认排除 `retired`）。 |
| `SessionStore.confirm_lesson` / `retire_lesson` / `restore_lesson` / `delete_lesson` | `(self, lesson_id: int) -> bool` | 状态机流转（`pending` ↔ `confirmed` / `retired`）或删除，同步更新 `updated_at` 与 FTS。 |
| `SessionStore.increment_lesson_hits` | `(self, lesson_ids: list[int]) -> None` | 批量递增注入命中教训的 `hits` 计数。 |
| `SessionStore.acquire_session_lock` | `(self, session_id: str, owner: str, force: bool = False) -> tuple[bool, str]` | 尝试原子抢占会话锁；若已被他者持有且非 `force` 返回 `(False, 持有者说明)`。 |
| `SessionStore.release_session_lock` | `(self, session_id: str, owner: str) -> None` | 仅当锁当前归属于 `owner` 时释放。 |
| `SessionStore.get_session_lock` | `(self, session_id: str) -> dict \| None` | 查询当前锁持有者 `locked_by` 与时间 `locked_at`。 |

### 3.3 `compressor` & `text_tokenize` & 维护模块

- **数据结构**：
  - `CompressionConfig(window_tokens: int = 128000, threshold_ratio: float = 0.7, recent_turns_keep: int = 6, enable_l1: bool = True, enable_l2: bool = True, tool_result_max_chars: int = 600, tool_result_keep_head: int = 200, tool_result_keep_tail: int = 100, summary_max_tokens: int = 1024, summary_retry: int = 1, summary_prompt: str = ..., max_consecutive_failures: int = 3)`
  - `CompressionResult(success: bool, history: list | None, strategy_used: str, folded_count: int = 0, summary_covers: int = 0, chars_before: int = 0, chars_after: int = 0, error_type: str | None = None, error_msg: str | None = None, duration_ms: int = 0, folded_originals: list[dict] | None = None)`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `ContextCompressor.__init__` | `(self, llm: Any, config: CompressionConfig \| None = None)` | 初始化压缩器，绑定 LLM 客户端与压缩阈值配置。 |
| `ContextCompressor.should_compress` | `(self, last_prompt_tokens: int \| None) -> bool` | 未熔断且 `last_prompt_tokens >= window_tokens * threshold_ratio` 时返回 `True`。 |
| `ContextCompressor.compress` | `(self, history: list[dict]) -> CompressionResult` | 保护 `history[0]` 与最近 `recent_turns_keep` 轮且不切散工具配对；先执行 L1 折叠（保留头 `200` + 尾 `100` 字并在 `folded_originals` 返回原文）；仍超标时调 LLM 执行 L2 滚动摘要（失败重试 1 次）。 |
| `ContextCompressor.register_success` / `register_failure` | `(self) -> None` | 记录摘要成功清零失败数，或连续失败达 `max_consecutive_failures(3)` 时触发熔断。 |
| `strip_meta` | `(history: list[dict]) -> list[dict]` | 剥离压缩器注入的内部元数据字段，确保消息列表可直接发往 OpenAI API。 |
| `text_tokenize.available` | `() -> bool` | 探测当前环境是否已成功加载 `jieba`。 |
| `text_tokenize.TOKENIZE_VERSION` | `int`（当前 `2`） | **分词规则版本号**。改 `tokenize()` 的切分规则时 +1；`ensure_search_index()` 比对它决定是否全量重建（`fts_tokenize_version` 这条 meta 是 2026-12-14 加的）。v1 = 只有中文 jieba；v2 = 英文段 dual 输出。 |
| `text_tokenize.tokenize` | `(text: str) -> str` | `@lru_cache` 加速中文词级切分；无 `jieba` 时原样返回不报错。英文段输出 **dual**：原文 + 驼峰拆开副本（`HiberbootEnabled Hiberboot Enabled`）—— `fts_en` 存原文（精确短语）、`fts_zh` 存 dual（子词），两张都查。 |
| `text_tokenize.split_identifier` | `(ident: str) -> list[str]` | 按驼峰边界拆标识符（两条规则：`([a-z])([A-Z])` 与 `([A-Z]+)([A-Z][a-z])`）。**数字不拆** —— 拆了 `YL-R1B` 会成 `YL-R 1 B`；标准库 583 个含数字标识符里 65% 数字在中间。 |
| `text_tokenize.add_word` | `(word: str, freq: int \| None = None) -> bool` | 动态向分词词典注册领域新词。 |
| `stale_locks.is_alive` | `(owner: str) -> bool` | 解析 `owner` 中的主机名与 PID，跨平台探测持有进程是否存活。 |
| `stale_locks.clean_stale_locks` | `(store, verbose: bool = False) -> list[dict]` | 扫描过期超过 `_GRACE_SECONDS=60` 且进程已退出的会话锁并清理，返回清理报告列表。 |
| `retention.plan` | `(store, now: datetime \| None = None) -> dict` | 依据 `RETENTION_DAYS=180`、`MAX_SESSIONS=500` 计算待归档与待清理目标（只读）。 |
| `retention.archive_sessions` | `(store, session_ids: list[str], out_dir: str) -> str \| None` | 将指定会话导出为 JSONL 归档文件，返回文件路径。 |
| `retention.purge_archive` | `(store, now: datetime \| None = None) -> int` | 清理超过 `ARCHIVE_DAYS=30` 的旧归档记录并返回清理数。 |
| `retention.run` | `(store, out_dir: str \| None = None, apply: bool = False, now: datetime \| None = None) -> dict` | 默认 `apply=False` 仅预览计划，显式 `True` 时执行导出与删除。 |
| `legacy_images.find_legacy` | `(store) -> list[dict]` | 扫描 `messages.payload` 中内嵌 `data:image/...;base64,` 的历史记录。 |
| `legacy_images.export_and_rewrite` | `(store, out_dir: str, apply: bool = False) -> dict` | 导出内嵌图片至独立目录并改写路径引用（默认 `apply=False` 仅 dry-run）。 |

---

## 4. 记忆、技能与自主学习接口（M5）

- **数据结构**：
  - `memory_select.Candidate(id: int, fact: str, category: str = '', source: str = 'unknown', confidence: float = 0.5, raw_score: float | None = None, relevance: float = 0.0)`
  - `memory_select.Selection(picked: list[Candidate] = [], dropped: list[tuple[Candidate, str]] = [], total_chars: int = 0)`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `MemoryExtractor.__init__` | `(self, llm, store, log_path: str \| None = None)` | 初始化记忆抽取器（绑定 LLM 与存储）。 |
| `MemoryExtractor.expand_query` | `(self, question: str) -> list[str]` | 调用 LLM 提炼 2–4 个 1–8 字名词检索词；异常或解析失败退回原始提问。 |
| `MemoryExtractor.extract_from_history` | `(self, history: list[dict], session_id: str) -> tuple[int, int]` | 旁路蒸馏长期事实（上限 `MAX_FACT_CHARS=120`，校验 `source`），支持 `replace_id` 原位覆盖冲突记忆；返回 `(新增数, 替换数)`。 |
| `memory.parse_terms` | `(text: str) -> list[str]` | 纯函数：清洗并解析查询扩展词列表。 |
| `memory.parse_facts_response` | `(text: str) -> list[dict[str, Any]]` | 纯函数：三级容错解析事实 JSON 响应，过滤超长或非法条目。 |
| `memory_select.normalise_relevance` | `(cands: list[Candidate]) -> None` | 原地将 FTS5 负 `bm25` 分按 `DROP_RANGE=6.0` 相对最优分归一化到 `[0, 1]`。 |
| `memory_select.select` | `(cands: list[Candidate], budget: int = 400, min_relevance: float = 0.3, min_confidence: float = 0.5, corpus_size: int \| None = None, weak_ratio: float \| None = None, max_items: int = 8) -> Selection` | 依次过相关性、置信度与 `NEAR_DUP_RATIO=0.8` 去重三道闸门（`corpus_size<=20` 时放宽 `weak_ratio=1.8`），按 `relevance*confidence` 降序在预算内装填。 |
| `Candidate.line` / `Selection.reason_summary` | `(self, label: str) -> str` / `(self) -> dict[str, int]` | 格式化单条注入行；汇总各淘汰原因计数。 |
| `confidence.structural` | `(source: str \| None, hits: int = 0, updated_at: str \| None = None, today: date \| None = None) -> float` | 计算客观结构分：来源基线（`0.9`/`0.6`/`0.5`）+ 命中加成（上限 `+0.1`）× 时间衰减（30/90 天）。 |
| `confidence.blend` | `(source: str \| None, model_conf: float \| None, hits: int = 0, updated_at: str \| None = None, today: date \| None = None) -> float` | 结构分（0.8 权重）与模型自评（0.2 权重）融合，裁剪 `[0.3, 0.95]`，`model_inferred` 封顶 `0.7`。 |
| `skills_manager.list_skills` | `() -> list[dict]` | 扫描 `skills/` 下合法子目录并解析 frontmatter 元数据（上限 `MAX_SKILLS=15`）。 |
| `skills_manager.load_skill` | `(name: str) -> str \| None` | 读取指定技能 `SKILL.md` 全文；不存在返回 `None`。 |
| `skills_manager.validate_skill` | `(name: str) -> tuple[bool, str]` | 校验目录名一致、必填字段与可执行步骤结构，返回 `(是否合法, 说明)`。 |
| `skills_manager.delete_skill` | `(name: str) -> bool` | 删除指定技能目录；不存在返回 `False`。 |
| `skills_manager.missing_prerequisites` | `(name: str) -> list[str]` | 通过 `shutil.which` 检查 `prerequisites.commands` 中缺失的系统命令。 |
| `skills_manager.build_skills_index` | `() -> str` | 生成紧凑的 `## 可用技能` 单行摘要索引供注入 system prompt。 |
| `lessons.has_correction_signal` | `(user_input: str) -> bool` | 正则匹配用户输入中的纠错/否定意图信号。 |
| `lessons.is_tool_error` | `(result: str) -> bool` | 判断工具返回是否属于客观异常（识别 `[ToolDispatch]`/`[错误]` 并排除 `NOOP_MARKERS` 用户取消）。 |
| `lessons.generate_lesson` | `(llm, event_text: str) -> list[dict]` | 调用 LLM 从纠错或报错事件中抽取结构化教训（含 `applies_when`），失败返回 `[]`。 |
| `self_improve.detect_tool_issue` | `(stats: dict) -> str \| None` | 扫描统计字典，返回首个满足 `calls >= 3` 且 `errors / calls > 0.30` 的工具名。 |
| `self_improve.generate_proposal` | `(llm, tool_name: str, stat: dict) -> dict` | 只读根因分析并输出 `{"root_cause", "changes", "verification"}` JSON；失败返 `{}`。 |
| `self_improve.verify_change` | `(file_path: str, run_pytest: bool = True) -> list[str]` | 依次执行 `py_compile` → 相对包路径 `import` → `pytest tests/ --ignore=tests/manual -q` → `core.py`/`main.py` 启动门；返回失败消息列表（空=全过）。 |
| `self_improve.rollback_file` | `(file_path: str, backup_path: str \| None) -> None` | `.bak` 备份恢复 + `git checkout --` 双保险回退。 |
| `self_improve.append_improve_log` | `(entry: dict) -> None` | 向 `logs/self-improve.jsonl` 追加量化评估记录。 |

---

## 5. 工具系统与 I/O 基础设施接口（M6 & M1）

### 5.1 `tools.registry` & `tools`

- **核心数据结构**：
  - `InterruptSignal(Exception)`：`/p` 打断异常，严禁被工具层或分发层吞并转为文本。
  - `Tool(name: str, schema: dict, handler: Callable[..., str], timeout: int | None = None, confirm: bool = False)`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `ToolRegistry.register` | `(self, name: str, description: str, parameters: dict[str, Any], handler: Callable[..., str], timeout: int \| None = None, confirm: bool = False, required: list[str] \| None = None)` | 注册工具 Schema、必填参数、执行器与默认超时。 |
| `ToolRegistry.set_confirm_provider` | `(self, provider: Callable[[str], str]) -> None` | 注入统一交互确认函数（供写文件 Diff/路径外确认及终端危险命令确认使用）。 |
| `ToolRegistry.get_tool_definitions` | `(self) -> list[dict]` | 导出符合 OpenAI `tools` 协议的 JSON Schema 列表。 |
| `ToolRegistry.list_tools` | `(self) -> list[str]` | 返回已注册工具名称列表。 |
| `ToolRegistry.get_tool_stats` | `(self) -> dict` | 返回按工具名汇总的 `calls`、`errors` 与最近 `error_samples` 统计快照。 |
| `ToolRegistry.dispatch` | `(self, tool_name: str, arguments: dict) -> str` | 校验存在性与必填参数 → 注入 `_confirm` → 若设 `timeout` 则手动 `ThreadPoolExecutor(1)` 执行并在 `finally` 调用 `executor.shutdown(wait=False, cancel_futures=True)` → `InterruptSignal` 原样重抛，其他异常格式化为 `[ToolDispatch]` 错误串并累计错误统计。 |
| `tools.create_default_registry` | `() -> ToolRegistry` | 装配 `terminal`、`read_file`、`write_file`、`edit_file`、`read_image`、`web_search`、`web_extract` 七个生产工具（不含未实现的 `screenshot`）。 |

### 5.2 工具处理器、进程管理与环境边界（M6）

- **数据结构**：`tools.tasks.TaskRecord(pid: int, command: str, started_at: float, status: str = 'running', descendants: list[int] = [])`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `tools.terminal.terminal_handler` | `(command: str, timeout: int \| None = None, _confirm=None, on_poll=None) -> str` | `DEFAULT_TIMEOUT=120`、`MAX_TIMEOUT=600`；`_CWD_FILE` 按 `os.getpid()` 隔离；`cygpath` 与 Git Bash 同源定位；实时流式读取并轮询打断，超时/打断强杀进程树并剥除清屏 ANSI 序列。 |
| `tools.terminal.set_interrupt_probe` | `(fn) -> None` | 注册运行中轮询的非阻塞打断探测回调。 |
| `tools.terminal.strip_ansi` | `(text: str) -> str` | 剥除文本中的 ANSI 转义与光标控制序列。 |
| `TaskRecord.elapsed` / `still_running` | `(self) -> float` / `(self) -> list[int]` | 计算任务耗时；检查仍存活的后代 PID 列表。 |
| `TaskRegistry` 方法集 | `register(pid, command) -> TaskRecord`, `note_descendants(rec)`, `finish(rec, timed_out)`, `lingering() -> list[TaskRecord]`, `all_tasks() -> list[TaskRecord]`, `kill_lingering() -> int`, `clear()` | 登记并追踪执行中子进程及其残留后代，支持统一清理与审计。 |
| `tools.tasks.kill_process_tree` | `(pid: int) -> tuple[bool, str]` | Windows 走 `taskkill /F /T` / ctypes、POSIX 走 `os.killpg` 递归强杀，返回 `(成功否, 说明)`。 |
| `tools.tasks.list_descendants` / `is_alive` | `(root_pid: int) -> list[int]` / `(pid: int) -> bool` | 枚举指定 PID 后代进程；探测单 PID 存活状态。 |
| `tools.tasks.format_lingering_report` | `(records: list[TaskRecord]) -> str` | 格式化输出超时后仍未退出的残留子进程警告报告。 |
| `tools.read_file.read_file_handler` | `(path: str = '', offset: int = 1, limit: int \| None = None, plan: bool = False, _confirm=None) -> str` | 多编码探测读取文本（分页行号输出）、解析 `.docx`/`.pdf`；`plan=True` 或命中 `_plan.md` 自动重定向到会话计划文件。 |
| `tools.write_file.write_file_handler` | `(path: str, content: str, mode: str = 'overwrite', verify: bool = True, line: int \| None = None, line_end: int \| None = None, plan: bool = False, _confirm=None) -> str` | 支持 `overwrite`/`append`/`line`；三级路径安全判定（`garage` 内直放 / 项目内确认 / 项目外二次确认）；`.tmp` + `os.replace()` 原子写；`.py` 语法校验；`plan=True` 强制锁路径并检查四段结构。<br>**〔2026-12-12〕"项目内"判定依据变更**：不再用 `os.getcwd()` 当项目根、不再用 `str.startswith` 判归属；改由 `workspace.PROJECT_ROOT`（`__file__` 推导）与 `workspace.is_inside_project()`（补分隔符比较）提供。原因是旧判定把同前缀兄弟目录（`dummy_old` 等）误判为项目内，跳过确认。<br>**〔2026-12-15〕读旧内容改走 `_read_existing()`** —— 三个 mode 原来各自 `open(..., "r", encoding="utf-8")` + 只 catch `(PermissionError, OSError)`；GBK 文件抛 `UnicodeDecodeError`（ValueError 子类、不是 OSError）会穿透到 dispatch。现在复用 `read_file._try_decode`；解不干净 → 返回 `[错误]：读取失败`。 |
| `tools.edit_file.edit_file_handler` | `(path: str, old_string: str, new_string: str, verify: bool = True, _confirm=None) -> str` | **按内容定位**替换：`old_string` 必须在文件里**恰好出现一次**（0 次 → 报「未找到」不猜；>1 次 → 报告出现次数与行号、要求模型补更多上下文）。`new_string=""` = 删除。确认在前（diff 预览）、原子写（`.hermes-tmp` + `os.replace`）、`.py` 语法检查。<br>**〔2026-12-15〕新增**：`output-truncation-survey.md` §5 P0 —— 从源头减重。<br>**〔2026-12-15〕编码**：读用 `open(..., "rb")` + `read_file._try_decode`（BOM / UTF-16 BOM / GBK）；**写回用读进来的那个编码**（否则 GBK 文件被写成乱码）+ 按原文件换行风格还原；解不干净 → 报 `[错误]` 不写坏内容；非 utf-8 时返回里标 `[编码: gbk]`。<br>**〔2026-12-15〕两条边界**：`new_content == old_content`（`old_string == new_string`）→ 直接 `[跳过] 文件内容无变化`（同 `write_file`），不走预览/重写；`UnicodeEncodeError`（GBK 文件 + 编码表示不了的字符如 emoji，**是 ValueError 子类不是 OSError**）→ 报可读错误 + 清 `.hermes-tmp` 残留，**文件不被改坏**。 |
| `tools.read_image.read_image_handler` | `(path: str, question: str \| None = None, _confirm=None) -> str \| dict` | 校验格式并缩放（`MAX_SIDE=1568`, `JPEG_QUALITY=85`）存盘 `garage/_img/`，成功返回带 `UNTRUSTED_NOTE` 的 `_multimodal` 字典。 |
| `tools.web_search.web_search_handler` | `(query: str, limit: int = 5) -> str` | 调用 Tavily Search API 返回结构化标题/URL/摘要；缺密钥或异常返回可读错误串。 |
| `tools.web_extract.web_extract_handler` | `(url: str, char_limit: int = 10000) -> str` | 抓取网页、剥离脚本样式并按 `char_limit` 截断正文返回。 |
| `env_probe.describe_environment` | `(shell_name: str) -> str` | 生成单行 `[SHELL: ...]` 平台路径风格与编码提示。 |
| `workspace` 工具集 | `set_plan_session(session_id: str \| None)`, `ensure() -> str`, `resolve(path: str) -> str`, `is_inside_garage(path: str) -> bool`, `clean() -> tuple[int, int]`, `listing() -> list[tuple[str, int]]` | 管理 `garage/` 临时工作区边界、相对路径默认落点与当前会话计划绑定。 |

### 5.3 UI、着色与输入基础设施（M1）

- **数据结构**：`ui.Message(kind: str, text: str = '', tool: str = '', args: Any = None, indent: str = '', raw: str = '')`

| 导出项 | 精确签名 | 实现契约、前后置条件与异常语义 |
|---|---|---|
| `UI.__init__` | `(self, renderer) -> None` | 绑定 `PlainRenderer` / `LineRenderer` / `SilentRenderer` 之一。 |
| `UI.build` / `emit` / `show` | `(kind: str, text: str = '', **kw) -> Message` / `(self, msg: Message) -> None` / `(self, kind: str, text: str = '', **kw) -> None` | 构造并渲染输出消息，触发 `trace_output`（当启用 `DUMMY_OUTPUT_TRACE` 时）。 |
| `UI.raw` / `prompt` | `(self, text: str = '', end: str = '\n') -> None` / `(self) -> str` | 线程安全直出文本；读取提示输出。 |
| `ui.safe_print` / `set_active_app` / `trace_output` | `(text: str, end: str = '\n') -> None` / `(app) -> None` / `(kind: str, text: str) -> None` | 加锁同步输出（兼容 `prompt_toolkit` 终端重绘）与追踪文件写入。 |
| `colors.paint` / `paint_prompt` | `(prefix: str, color_code: str) -> str` / `(prefix: str, color_code: str) -> str` | 包裹 ANSI 24-bit 色彩；`paint_prompt` 按 `_HAS_READLINE` 决定是否加 `\001/\002`。 |
| `input_layer.read_input` / `read_plain` / `read_input_with_drop` | `(prompt: str) -> str` / `(prompt: str, agent=None) -> str` / `(prompt: str, agent=None) -> tuple[str, dict \| None]` | 读取用户输入（`prompt_toolkit` 优先，大段粘贴 `>2000` 字转存 `_paste/`）并探测拖入文件/图片。 |
| `input_layer` 辅助函数 | `detect_file_drop(text) -> dict \| None`, `format_drop_message(drop) -> str`, `looks_like_path(text) -> bool`, `is_known_command(text) -> bool`, `set_model_name(model) -> None`, `take_round_files() -> list[str]`, `cleanup_files(paths) -> int`, `estimate_tokens(text) -> int` | 路径/命令识别、按上下文 `INLINE_RATIO=0.15` 判定内联或提示工具读取、每轮临时文件托管与清理。 |
| `input_source.InputSource`（及 `ListenerSource` / `QueueSource`） | `take(self) -> str \| None`, `poll(self) -> bool`, `drain(self) -> None` | 统一异步打断源接口（分别适配后台键盘监听线程与测试队列注入）。 |
| `input_source.is_interrupt` / `strip_prefix` | `(text: str) -> bool` / `(line: str) -> str` | 识别 `/p` 等多输入法前缀并剥离提取后续纠偏指令。 |
