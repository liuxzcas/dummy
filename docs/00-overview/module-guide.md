# Dummy Agent 模块指南（Module Guide, MG）

> **文档基线**：`main`（`568e7a6`，共 36 个 Python 模块：根目录 26 个 + `tools/` 下 10 个）  
> **分解原则**：按 Parnas 信息隐藏（Information Hiding）原则拆分——每个模块封装一个独立的设计决策、外部协议或易变点（Secret），上层仅通过其稳定契约交互。  
> **关联文档**：[系统需求规格（SRS）](./system-requirements.md) · [模块接口规格（MIS）](./module-interface-specification.md)

---

## 1. 分层架构与依赖拓扑

```mermaid
flowchart TD
    UI["M1 入口与人机交互<br/>main / input_layer / input_source / ui / colors"]
    CORE["M2 核心编排与上下文<br/>core / prompt / llm / turn_context / interaction_mode"]
    GUARD["M3 护栏与参数防护<br/>tool_guardrails / arg_guard"]
    LEARN["M5 记忆、技能与自主学习<br/>memory / memory_select / confidence / skills_manager / lessons / self_improve"]
    MEM["M4 持久化、压缩与检索<br/>session_store / compressor / text_tokenize / stale_locks / retention / legacy_images"]
    TOOLS["M6 工具执行与环境<br/>tools/* / env_probe / workspace"]

    UI --> CORE
    CORE --> GUARD
    CORE --> LEARN
    CORE --> MEM
    CORE --> TOOLS
    GUARD --> LEARN
    LEARN --> MEM
    TOOLS --> MEM
```

### 跨层核心不变量
1. **Prompt Cache 前缀不变量**：仅 `core.DummyAgent._inject_section()` 可改写 `history[0]`，段间严格以 `\n\n` 分隔、段内仅用 `\n`，固定顺序为：静态提示词 → `cwd` → `workspace` → `## 可用技能` → `已知事实(记忆):` → `相关历史记录:` → `已知教训(规则):` → `当前时间:`。
2. **输入输出与确认收口**：M2–M6 严禁裸调 `input()` 或未同步的 `print()`，须统一经由 `ui.UI` / `ui.safe_print()`、`InputSource` 及注入的 `_confirm` 回调完成人机交互。
3. **打断穿透不变量**：`tools.registry.InterruptSignal` 必须穿透 `ToolRegistry` 与工具执行器直达 `DummyAgent.chat()` 主循环，中间层不得吞并转为错误字符串。
4. **工具配对不变量**：所有发往 `LLMClient.chat()` 与落盘 `SessionStore.save_history()` 的消息序列，必须经过 `repair_tool_pairing()` / `close_interrupted_tool_sequence()` 保证 `assistant(tool_calls)` 与 `tool(tool_call_id)` 严密配对。

---

## 2. 模块目录与具体实现细节

> 下表各层均与 [MIS](./module-interface-specification.md) 对应章节一一映射，标明了每个模块封装的设计秘密、关键数据结构、核心阈值与具体实现机制。

### M1 入口与人机交互层（对应 MIS §5.3）

| 模块 | 行数 | 隐藏的秘密（Secret） | 核心数据结构与实现细节 |
|---|---:|---|---|
| `main.py` | 742 | CLI 参数解析、REPL 主循环与斜杠命令路由 | 启动时加载 `.env`、初始化 `SessionStore` 并先调用 `stale_locks.clean_stale_locks()`；装配 `ToolRegistry`（`create_default_registry()`）与 `DummyAgent`，支持 `--resume` / `--session` 恢复。REPL 分发 `/quit`、`/help`、`/reset`、`/sessions`、`/resume`、`/history`、`/search`、`/memories`、`/lessons`、`/skills`、`/improve`、`/mode`、`/clean`、`/usage`；退出或 `Ctrl+C` 时确保释放当前会话锁并清理本轮临时文件。 |
| `input_layer.py` | 760 | 输入后端选型、大段粘贴转存与文件拖入探测 | 优先使用 `prompt_toolkit`（历史记录与多行粘贴检测），无库退回 `input()`。超过 `PASTE_CHAR_THRESHOLD=2000` 的多行粘贴落盘至 `_PASTE_DIR`（`garage/_paste/`）并登记到轮次清理表，轮末由 `take_round_files()` + `cleanup_files()` 回收。`detect_file_drop()` 识别引号/转义路径与图片扩展名，按模型上下文比例 `INLINE_RATIO=0.15` 决定直接内联文本或提示改用 `read_file` / `read_image`。 |
| `input_source.py` | 149 | 异步打断信号来源（键盘线程 vs 测试队列） | 定义统一抽象 `InputSource`（`take/poll/drain`）：`ListenerSource` 包装后台键盘线程 `_InterruptListener`，`QueueSource` 包装 `queue.Queue` 供自动化测试注入。统一识别 `INTERRUPT_PREFIXES=('/p', '、p', '／p', '＼p', '。p')`，并用 `strip_prefix()` 提取紧跟的纠偏文本。 |
| `ui.py` | 589 | 线程安全输出、渲染器切换与输出追踪 | 定义统一事件结构 `Message(kind, text, tool, args, indent, raw)`；通过模块级锁保护 `safe_print()` 与 `prompt_toolkit` 重绘兼容，并过滤 `_CLEAR_SEQS` 清屏序列防止子进程破坏终端画面；提供 `PlainRenderer`、`LineRenderer`、`SilentRenderer` 三种渲染后端；设置 `DUMMY_OUTPUT_TRACE=1` 时通过 `trace_output()` 将输出事件写入追踪日志。 |
| `colors.py` | 135 | 24-bit ANSI 调色与 `readline` 宽字符隔离 | 导出真彩色 RGB 常量（`CYAN`、`GREEN`、`YELLOW`、`RED` 等）。探测 `_HAS_READLINE`：存在 `readline` 时 `paint_prompt()` 用 `\001...\002` 包裹控制码防止光标偏移；Windows 无 `readline` 环境直接输出原样序列避免控制符泄漏。 |

---

### M2 核心编排与上下文组装层（对应 MIS §1）

| 模块 | 行数 | 隐藏的秘密（Secret） | 核心数据结构与实现细节 |
|---|---:|---|---|
| `core.py` | 2387 | 工具循环控制流、Prompt Cache 分段注入与旁路触发 | 暴露 `DummyAgent` 主控：<br>1. **幂等分段注入（`_inject_section`）**：按 `marker` 查找起止并幂等替换或连同前置 `\n\n` 移除，严格维持 8 段顺序。<br>2. **单轮循环（`chat`）**：轮初重置护栏、`TurnContext` 与 `arg_guard.reset_streak()`；检查 `plan_gate_pending()` 注入开工提醒；调用 `LLMClient.chat()` 后经 `arg_guard.guard()` 判断参数串是否截断（**判据是解析策略：只有正则兜底路径才判**，与 `finish_reason` 无关——见下方勘误）；工具调用经 `ToolCallGuardrailController` 评估与记录；报错时旁路生成 `pending` 教训（每轮上限 `MAX_TOOL_ERROR_REFLECTIONS_PER_TURN=1`）；轮询 `InputSource` / 捕获 `InterruptSignal`，中断时调用 `close_interrupted_tool_sequence()` 封口并返回 `INTERRUPTED_TEXT`（带 `/p` 新指令则原地继续）。<br>3. **后台/收尾钩子**：超限调用 `ContextCompressor.compress()` 并由 `store.archive_tool_results()` 归档原文；轮末调用 `MemoryExtractor.extract_from_history()`、纠错教训抽取、`cleanup_files()` 并持久化 `save_history()`。 |
| `prompt.py` | 229 | 静态 System Prompt 模板与平台特征描述 | `build_system_prompt(tool_names)` 基于 `SYSTEM_PROMPT_TEMPLATE` 动态拼装注册工具清单与 `_describe_os()` 平台描述；进程内恒定输出、严禁写入动态时间，确保 KV-Cache 静态头部命中。 |
| `llm.py` | 368 | OpenAI 兼容协议适配、窗口映射表与缓存统计 | `LLMClient` 封装同步 `chat.completions.create`，记录最近 `usage` 与 `reasoning_content`。`MODEL_WINDOWS` 映射主流模型上下文上限（默认 `DEFAULT_WINDOW_TOKENS=128000`）；`extract_cached_tokens()` 兼容 OpenAI `prompt_tokens_details.cached_tokens` 与 DeepSeek `prompt_cache_hit_tokens`；`is_local_endpoint()` 识别本机与内网保留地址。 |
| `turn_context.py` | 536 | 计划文件语法解析与客观运行账本 | 计划文件优先绑定会话 `garage/_plan_<session_id[:8]>.md`（兼容旧 `_plan.md`）。正则解析 `## 目标`、`## 读到的`、`## 推断`/`## 假设`/`## 待确认`、`## 步骤`（判据前缀 `命令:`/`量:`/`计数:`）及 `## 完成情况`（`✅`/`☑`/`[x]`/`✔`/`~~`）。`TurnContext` 维护 `changed` 与最多 `MAX_RUNS=12` 条 `RunRecord(tool, summary, outcome, report)`（单条摘要截断 `MAX_DIGEST=160` 字），生成开工提醒与收尾对照上下文。 |
| `interaction_mode.py` | 132 | Mode A/B 推断前提确认策略与订阅广播 | 管理进程内全局模式（默认 `MODE_A='a'` 标注不阻塞；可选 `MODE_B='b'` 未确认推断阻塞询问）。`normalise()` 兼容别名；`set()` 去重合法变更并通知 `subscribe()` 回调列表（返回取消订阅闭包）。 |

---

### M3 护栏与参数防护层（对应 MIS §2）

| 模块 | 行数 | 隐藏的秘密（Secret） | 核心数据结构与实现细节 |
|---|---:|---|---|
| `tool_guardrails.py` | 333 | 重复工具调用签名归一化与连错旁注规则 | 通过 `canonical_tool_args()` 计算 SHA-256 生成 `ToolCallSignature(tool_name, args_hash)`，配置封装于 `GuardrailConfig`（默认 `exact_failure_report_after=6`、`no_progress_report_after=6`，区分 `IDEMPOTENT_TOOLS` 与 `MUTATING_TOOLS`）。`ToolCallGuardrailController.after_call()`（未传 `failed` 时调 `lessons.is_tool_error()`）统计相同签名重复/连错，产出 `GuardrailDecision` 并通过 `build_report()` / `append_guidance()` 附加观察旁注引导模型换路，**不直接硬拦截执行**；每轮 `reset_for_turn()` 清零，不跨轮连坐。 |
| `arg_guard.py` | 216 | 不完整 JSON 工具参数截断识别与草稿落盘 | `looks_truncated()` 检查括号平衡与未闭合引号识别 `max_tokens` 截断。对 `TOOLS_WITH_PARTIAL={'write_file'}` 调用 `save_partial()`（跳过前后 `EDGE=200` 边界防误截）落盘至 `garage/_partial_*.txt`（上限 `MAX_PARTIALS=20` 份滚动清理）；连续截断达 `REPEAT_HINT_THRESHOLD=2` 次时，在 `truncation_message()` 中升级强提示要求分段写入。<br>**〔2026-12-12 修〕`guard()` 增加 `parse_strategy` 参数**：传 `"json"`/`"json5"`（标准或 json5 解析成功）时直接放行，不再用 `looks_truncated()` 启发式猜。原因是启发式把**合法参数**判成截断——实测 12 个场景 3 个误判（正文含不配平花括号，写模板/正则/CSS 时常见），后果是工具不执行、文件不落盘。只有 `"regex"`（正则兜底）才保留截断判定。不传该参数时退回旧行为。 |

---

### M4 持久化、检索与压缩层（对应 MIS §3）

| 模块 | 行数 | 隐藏的秘密（Secret） | 核心数据结构与实现细节 |
|---|---:|---|---|
| `session_store.py` | 1615 | SQLite Schema 迁移、FTS5 双表路由与配对修复 | **Schema（6 主表 + 2 虚拟表）**：`sessions`（含 `locked_by`/`locked_at` 与 token 累加）、`messages`（唯一索引 `(session_id, sequence)`，`payload` JSON）、`tool_result_archive`（唯一键 `(session_id, tool_call_id)`）、`memories`、`lessons`、`meta`、`fts_en`（原文 + `porter`）与 `fts_zh`（`jieba` 分词 + `porter`）。<br>**核心机制**：`save_history()`/`add_memory()`/`add_lesson()` 单事务同步增量 FTS；`search()` 先 `ensure_search_index()`，将混合查询按连续中/英文片段拆分，中文分词后 `OR` 查 `fts_zh` 并经 `_restore_snippets()` 回原表取无空格原文（`source=='message'` 联合限定 `(session_id, sequence)` 防跨会话碰撞），`OperationalError` 降级返回 `[]`；纯函数 `repair_tool_pairing()` 与 `close_interrupted_tool_sequence()` 保障工具配对不变量。 |
| `compressor.py` | 431 | 两级历史压缩策略（L1 折叠 + L2 增量摘要） | 由 `CompressionConfig` 驱动：`should_compress()` 在 `last_prompt_tokens >= window_tokens * threshold_ratio(0.7)` 且未熔断时触发。**L1** 保护最近 `recent_turns_keep=6` 轮与 `history[0]`，将更早超过 `600` 字的 `tool` 结果截留头 `200` + 尾 `100` 字并在 `CompressionResult.folded_originals` 返回原文供归档；**L2** 仍超标时调用 LLM 生成滚动摘要（`summary_max_tokens=1024`，失败重试 `1` 次，连续失败 `3` 次熔断）。压缩全程保持工具配对完整，`strip_meta()` 负责发包前剥除内部元字段。 |
| `text_tokenize.py` | 98 | 中文词级分词后端与无库降级 | 封装 `jieba` 分词（`@lru_cache` 缓存高频片段）与正则 `_SEG` 中英边界切分；提供 `add_word()` 扩展领域词；环境缺少 `jieba` 时 `available()` 返回 `False`，`tokenize()` 原样返回不抛异常。 |
| `stale_locks.py` | 132 | 跨平台会话锁存活探测与清理 | `is_alive()` 解析 `locked_by` 主机名与 PID（POSIX `os.kill(pid, 0)` / Windows `OpenProcess`）；`clean_stale_locks()` 在超过 `_GRACE_SECONDS=60` 宽限期后清理死进程遗留锁并返回清理报告列表。 |
| `retention.py` | 211 | 冷会话归档导出与过期清理策略 | 策略阈值：`RETENTION_DAYS=180`、`MAX_SESSIONS=500`、`ARCHIVE_DAYS=30`、`LOCK_TTL_SECONDS=86400`。`plan()` 计算待处理集合，`archive_sessions()` 导出 JSONL，`purge_archive()` 清理过期归档；`run(..., apply=False)` 默认 dry-run（待接入 CLI 命令）。 |
| `legacy_images.py` | 184 | 历史库内嵌 `data:image` base64 导出迁移 | `find_legacy()` 扫描 `messages.payload` 中仍内嵌 base64 图片的记录；`export_and_rewrite(..., apply=False)` 导出至 `_img/` 并改写路径引用以瘦身数据库（默认 dry-run）。 |

---

### M5 记忆、技能与自主学习层（对应 MIS §4）

| 模块 | 行数 | 隐藏的秘密（Secret） | 核心数据结构与实现细节 |
|---|---:|---|---|
| `memory.py` | 292 | 查询扩展与旁路事实蒸馏 | `MemoryExtractor`：`expand_query()` 提炼 2–4 个 1–8 字名词检索词（失败退回原问句）；`extract_from_history()` 旁路蒸馏长期事实（上限 `MAX_FACT_CHARS=120`，校验 `source ∈ {'user_said','model_inferred','unknown'}`），支持 `replace_id` 原位覆盖冲突事实并返回 `(新增数, 替换数)`；纯函数 `parse_terms()` / `parse_facts_response()` 三级容错解析。 |
| `memory_select.py` | 239 | 记忆三道闸门筛选与预算装填 | 定义 `Candidate` 与 `Selection`。`normalise_relevance()` 将 FTS5 负 `bm25` 按 `DROP_RANGE=6.0` 归一化到 `[0, 1]`。`select()` 依次过相关性（`>=0.3`）、置信度（`>=0.5`）与 `NEAR_DUP_RATIO=0.8` 近似重复三道闸门（小语料 `corpus_size<=20` 时按 `WEAK_RATIO=1.8` 放宽），按 `relevance*confidence` 降序在 `BUDGET_CHARS=400` / `MAX_ITEMS=8` 上限内装填，`.reason_summary()` 统计落选原因。 |
| `confidence.py` | 168 | 结构化客观置信度与混合融合公式 | `structural()` 基于来源基线（`user_said=0.9`、`model_inferred=0.6`、`unknown=0.5`）+ 命中加成（`min(hits*0.03, 0.1)`）× 时间衰减（30 天内 `1.0`、30–90 天 `0.9`、>90 天 `0.8`）。`blend()` 以 `MODEL_WEIGHT=0.8` 偏重结构分与模型自评融合，裁剪 `[0.3, 0.95]` 且对 `model_inferred` 强制封顶 `INFERRED_CEILING=0.7`。 |
| `skills_manager.py` | 245 | `SKILL.md` Frontmatter 解析与技能生命周期 | 扫描 `skills/` 目录（上限 `MAX_SKILLS=15`）解析 YAML frontmatter；`missing_prerequisites()` 用 `shutil.which` 检查 `prerequisites.commands`；`validate_skill()` 校验目录名、必填字段与可执行步骤；`build_skills_index()` 生成单行紧凑 `## 可用技能` 索引注入 system prompt。 |
| `lessons.py` | 185 | 纠错信号探测与结构化教训生成 | `has_correction_signal()` 正则匹配用户纠正意图；`is_tool_error()` 识别 `[ToolDispatch]`/`[错误]` 并排除 `NOOP_MARKERS`（如 `[用户取消]`、`[未执行]`）；`generate_lesson()` 调用 LLM 抽取含 `applies_when` 的 JSON 教训以 `pending` 状态入库。 |
| `self_improve.py` | 245 | 错误率触发阈值、三层分区与四级验证门链 | 1. **触发**：`detect_tool_issue()` 要求 `calls >= MIN_ERRORS(3)` 且 `errors/calls > 0.30`。<br>2. **分区与改写**：`_is_allowed_file()` 封锁 `.git` 与项目外路径；`_generate_new_content()` 必须向 LLM 传入原文件全文及行数/字符数锚点。<br>3. **四级验证门链（`verify_change`）**：依次执行 `py_compile` → 相对 `PROJECT_ROOT` 包路径 `import` → `pytest tests/ --ignore=tests/manual -q` → `core.py`/`main.py` 启动门 `from core import DummyAgent`。失败调用 `rollback_file()`（`.bak` + `git checkout --` 双保险），全过程由 `append_improve_log()` 追加至 `logs/self-improve.jsonl`。 |

---

### M6 工具执行与环境支撑层（对应 MIS §5.1 & §5.2）

| 模块 | 行数 | 隐藏的秘密（Secret） | 核心数据结构与实现细节 |
|---|---:|---|---|
| `tools/__init__.py` | 204 | 默认工具装配与 JSON Schema 注册 | `create_default_registry()` 集中定义并注册 `terminal`、`read_file`、`write_file`、`read_image`、`web_search`、`web_extract` 六个生产工具及其 Schema、必填项与超时策略（不含未实现的 `screenshot`）。 |
| `tools/registry.py` | 413 | 非阻塞超时包装、`/confirm` 注入与异常收口 | 定义 `InterruptSignal`、`Tool` 与 `ToolRegistry`。`dispatch()` 校验工具与必填参数、注入 `_confirm` 回调；配置 `timeout` 时手动创建 `ThreadPoolExecutor(1)` 并在 `finally` 中 `executor.shutdown(wait=False, cancel_futures=True)` 防线程挂死；`InterruptSignal` 原样重抛，其余异常统一格式化为 `[ToolDispatch]` 错误文本并累计 `calls`/`errors`/`error_samples` 统计。 |
| `tools/terminal.py` | 756 | Git Bash/cygpath 定位、MSYS 路径转换与进程隔离 cwd | `terminal_handler()`（`DEFAULT_TIMEOUT=120`, `MAX_TIMEOUT=600`）：`_find_bash()` 绕过 PATH 抢占；`_find_cygpath()` 按与 bash 同目录 → `../usr/bin` → `shutil.which` → `None` 定位，先剥 `/cygdrive/` 再交 `cygpath -w` 转换 `/tmp` 等映射，失败退回盘符正则；`Temp/dummy-terminal-cwd-<os.getpid()>.txt` 实现进程隔离 `cwd`，`_safe_cwd()` 在目录被删时逐级回退；流式 `read1()` 轮询 `interrupt_probe()`，超时/打断调用 `tasks.kill_process_tree()` 并经 `strip_ansi()` 剥除清屏控制符。 |
| `tools/tasks.py` | 369 | 跨平台进程树强杀与残留子进程审计 | 定义 `TaskRecord(pid, command, started_at, status, descendants)` 与 `TaskRegistry`。Windows 走 `taskkill /F /T` / ctypes，POSIX 走 `os.killpg` 递归强杀；`lingering()` 与 `format_lingering_report()` 在超时后汇报仍存活的残留后代进程。 |
| `env_probe.py` | 105 | 平台终端编码与路径风格声明 | `describe_environment(shell_name)` 生成单行 `[SHELL: ...]` 平台路径风格与编码提示注入 system prompt。 |
| `tools/read_file.py` | 320 | 多编码探测、乱码识别与办公文档解析 | `read_file_handler()` 按 `utf-8-sig` → `utf-8` → `gb18030`/`gbk` 探测并检查 `_MOJIBAKE_MARK`；支持 `offset`/`limit` 分页行号；支持 `.docx`/`.pdf` 文本提取；`plan=True` 或命中 `_plan.md` 自动重定向至当前会话计划文件。 |
| `tools/write_file.py` | 427 | 原子写、行级编辑、Diff 确认与计划模式收口 | `write_file_handler()` 支持 `overwrite`/`append`/`line` 模式；三级路径判定（`garage` 内直放 / 项目内 Diff 确认 / 项目外二次确认）；`.tmp` + `os.replace()` 原子落盘；`.py` 文件默认 `py_compile` 语法校验；`plan=True` 或 `_looks_like_plan()` 强制写入 `garage/_plan_<session_id[:8]>.md` 并校验四段结构（缺段仅告警提示不拒写）。<br>**〔2026-12-12 修〕"项目内"的判定改了**：原来 `project_root = os.getcwd()` + `full_path.startswith(project_root)`，两个都错——根跟着启动目录走；字符串前缀把 `dummy_old` / `dummy2` / `dummyX` 这类兄弟目录判成项目内（实测 7 条路径 5 条误判），导致**跳过确认直接写**。现在根取 `workspace.PROJECT_ROOT`（从 `__file__` 推导，不随安装路径变），归属判定走 `workspace.is_inside_project()`（规范化后补分隔符比较）。 |
| `tools/read_image.py` | 213 | 图片缩放压缩、安全隔离与多模态内容块构造 | `read_image_handler()` 校验扩展名，缩放至 `MAX_SIDE=1568` 并按 `JPEG_QUALITY=85` 转码保存至 `garage/_img/`；成功返回带 `UNTRUSTED_NOTE`（防图内提示词注入）的 `_multimodal` 多模态块字典。 |
| `tools/web_search.py` | 120 | Tavily Search API 协议与结果摘要 | `web_search_handler()` 读取 `TAVILY_API_KEY` 请求 Tavily Search，返回结构化标题/URL/摘要；缺密钥或超时返回可读错误串。 |
| `tools/web_extract.py` | 120 | 网页正文抓取、HTML 清洗与长度截断 | `web_extract_handler()` 抓取 URL、剥离脚本样式并按 `char_limit=10000` 截断返回，捕获网络与编码异常。 |
| `tools/screenshot.py` | 67 | 预留截图工具占位 | 未实现占位模块，未在 `tools/__init__.py` 中注册。 |
| `workspace.py` | 156 | `garage/` 临时工作区边界与计划文件绑定 | 管理 `PROJECT_ROOT/garage`：`resolve()` 将相对路径默认映射至 `garage/`（绝对路径保持原样）；`set_plan_session()` 绑定当前会话计划前缀；`clean()` 清理工作区并返回清理统计。 |

---

## 3. 需求 ↔ 模块可追溯矩阵

| SRS 需求 | 核心实现模块 | 关键契约与机制落地（对应 MIS） |
|---|---|---|
| **FR-1** 核心对话循环与配对收口 | `core`, `session_store`, `input_source`, `llm` | `DummyAgent.chat()`, `repair_tool_pairing()`, `close_interrupted_tool_sequence()`, `InterruptSignal` |
| **FR-2** 工具执行、超时与安全边界 | `tools/registry`, `tools/terminal`, `tools/tasks`, `tools/write_file`, `tools/read_file`, `tools/read_image`, `tools/web_*`, `arg_guard`, `tool_guardrails`, `env_probe`, `workspace` | `ToolRegistry.dispatch()` 非阻塞超时、`kill_process_tree()`、三级路径确认、原子写、`arg_guard.guard()`、`ToolCallGuardrailController` |
| **FR-3** 压缩与多进程持久化 | `compressor`, `session_store`, `stale_locks`, `retention`, `legacy_images` | `ContextCompressor.compress()`（L1/L2）、`tool_result_archive`、`acquire_session_lock()` + `clean_stale_locks()` |
| **FR-4** FTS5 检索与跨会话记忆 | `session_store`, `text_tokenize`, `memory`, `memory_select`, `confidence` | `fts_en`/`fts_zh` 双表、`search()` + `_restore_snippets()`、`MemoryExtractor`、`memory_select.select()`、`confidence.blend()` |
| **FR-5** 技能、教训与自我改进 | `skills_manager`, `lessons`, `self_improve`, `core` | `build_skills_index()`、`generate_lesson()`、`verify_change()` 四级门链、`rollback_file()`、`append_improve_log()` |
| **FR-6** 主动规划、模式与 I/O | `turn_context`, `interaction_mode`, `input_layer`, `ui`, `colors` | `plan=True` 协议、`TurnContext`、`interaction_mode.set()`、`input_layer` 粘贴/拖放、`UI` 渲染器 |
| **FR-7** CLI 命令与可观测性 | `main`, `llm`, `ui`, `core` | 斜杠命令路由、`trace_output()`、`format_usage_line()`、`logs/self-improve.jsonl` |
| **NFR-1** Prompt Cache 稳定性 | `core`, `prompt` | `DummyAgent._inject_section()` 幂等区块替换、`build_system_prompt()` 静态头部 |
| **NFR-2 ~ NFR-5** 性能/兼容/测试 | `tools/registry`, `tools/tasks`, `tools/terminal`, `session_store`, `pytest.ini`, `tests/conftest.py` | 进程隔离 `_CWD_FILE`、`cygpath` 同源定位、`fast_tools` 替身、`timing` marker |

---

## 4. 模块演化与结构债提示

1. **`core.py`（2387 行）与 `session_store.py`（1615 行）**：均已超过项目内 `architecture-review.md` 设定的 1500 行警戒线。后续接入 Cron/Gateway 前，宜从 `core.py` 拆出 `injections.py`（system 分段注入）、`interrupt.py`（打断监听）及 `/improve` 闭环编排，并为 `SessionStore` 抽取统一连接上下文辅助函数。
2. **`tools/screenshot.py`**：当前仍为占位实现，不纳入默认工具注册表。
3. **`retention.py` 与 `legacy_images.py`**：算法与 dry-run 逻辑已完成，目前作为独立维护模块存在，尚未挂载到 `main.py` 斜杠命令。
