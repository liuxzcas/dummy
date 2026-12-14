# Dummy Agent 模块指南（Module Guide, MG）

> **文档基线**：`main`（`568e7a6`，共 36 个 Python 模块：根目录 26 个 + `tools/` 下 10 个）  
> **分解原则**：按 Parnas 信息隐藏（Information Hiding）原则拆分——每个模块封装一个独立的设计决策、外部协议或易变点（Secret），上层仅通过其稳定契约交互。  
> **关联文档**：[系统需求规格（SRS）](./system-requirements.md) · [模块接口规格（MIS）](./module-interface-specification.md)

---

## 1. 模块间数据流框图（Block Diagram）

下图展示全部运行时核心模块之间**真实传递的数据流向与载荷内容**，按“输入接入 → 上下文组装 → LLM 与护栏循环 → 工具执行与环境 → 持久化与旁路学习”划分：

```mermaid
flowchart LR
    subgraph M1["M1 入口与交互层"]
        MAIN["main.py<br/>CLI / REPL / 命令路由"]
        IN["input_layer.py<br/>输入 / 大粘贴落盘 / 文件拖入"]
        SRC["input_source.py<br/>异步打断队列 (/p)"]
        UI["ui.py + colors.py<br/>Message / 渲染器 / 线程安全输出"]
    end

    subgraph M2["M2 核心编排与上下文层"]
        CORE["core.py (DummyAgent)<br/>主循环 + history[0] 分段注入"]
        PROMPT["prompt.py<br/>静态 System 模板"]
        TURN["turn_context.py<br/>_plan 语法解析 + 本轮运行账本"]
        MODE["interaction_mode.py<br/>Mode A/B 推断确认策略"]
        LLM["llm.py (LLMClient)<br/>OpenAI 兼容接口 + token/缓存统计"]
    end

    subgraph M3["M3 护栏与防护层"]
        ARG["arg_guard.py<br/>JSON 截断探测 + 草稿落盘"]
        GUARD["tool_guardrails.py<br/>签名去重 + 连错观察报告"]
    end

    subgraph M5["M5 记忆、技能与学习层"]
        SKILLS["skills_manager.py<br/>SKILL.md 索引"]
        MEM["memory.py<br/>expand_query + 事实蒸馏"]
        MSEL["memory_select.py + confidence.py<br/>三道闸门 + 混合置信度"]
        LESS["lessons.py<br/>纠错信号 + pending 教训"]
        IMPR["self_improve.py<br/>提案 + 四级验证门链 + 回退"]
    end

    subgraph M4["M4 持久化、压缩与检索层"]
        DB["session_store.py<br/>SQLite 6表 + fts_en/fts_zh + 配对修复"]
        TOK["text_tokenize.py<br/>jieba 分词"]
        COMP["compressor.py<br/>L1 折叠 + L2 摘要"]
        LOCKS["stale_locks.py<br/>死进程锁清理"]
    end

    subgraph M6["M6 工具执行与环境层"]
        REG["tools/registry.py<br/>Schema 校验 + 超时包装 + 统计"]
        TEXEC["tools/terminal + read_file + write_file<br/>read_image + web_search + web_extract"]
        TASKS["tools/tasks.py + env_probe.py<br/>进程树强杀 + SHELL 声明"]
        WS["workspace.py<br/>garage/ 边界 + _plan 会话绑定"]
    end

    MAIN -->|"启动清理过期锁"| LOCKS
    MAIN -->|"user_input / 斜杠命令"| CORE
    IN -->|"文本 + 拖入路径/图片 + 粘贴路径"| MAIN
    SRC -->|"/p 打断与纠偏文本"| CORE
    CORE -->|"Message / _confirm 请求"| UI
    UI -->|"终端渲染 + 追踪日志"| MAIN

    PROMPT -->|"静态头部"| CORE
    SKILLS -->|"## 可用技能索引"| CORE
    TURN -->|"开工提醒 / 收尾对照"| CORE
    MODE -->|"Mode A/B 状态"| CORE
    CORE -->|"user_input"| MEM
    MEM -->|"扩展检索词"| DB
    DB -->|"BM25 候选记忆/历史/教训"| MSEL
    MSEL -->|"筛选后记忆/教训块"| CORE

    CORE -->|"history + tool_defs"| LLM
    LLM -->|"reply / tool_calls / usage"| CORE
    LLM -->|"length 截断原始 JSON"| ARG
    ARG -->|"草稿路径 + 续写提示"| CORE

    CORE -->|"tool_name + args"| GUARD
    GUARD -->|"观察者引导报告"| CORE
    CORE -->|"tool_name + args + _confirm"| REG
    REG -->|"分发调用"| TEXEC
    TEXEC -->|"读写 _plan / garage 相对路径"| WS
    TEXEC -->|"子进程 PID / SHELL 提示"| TASKS
    TEXEC -->|"文本结果或 _multimodal 图片块"| REG
    REG -->|"结果 + 错误统计"| CORE
    REG -->|"calls / errors 统计"| IMPR
    CORE -->|"note_tool_result"| TURN

    CORE -->|"超窗 history"| COMP
    COMP -->|"摘要调用"| LLM
    COMP -->|"L1 折叠原文"| DB
    CORE -->|"tool 报错 / 用户纠正"| LESS
    CORE -->|"history + 记忆 + 教训 + usage"| DB
    DB <-->|"中文分词"| TOK
```

---

## 2. 完整复杂对话 Session 时序与逻辑流程

下面的时序图展示**一次包含多轮工具调用、JSON 参数截断恢复、文件写确认、`/p` 异步打断、L1/L2 上下文压缩、以及旁路记忆/教训抽取**的完整复杂 Session 生命周期：

```mermaid
sequenceDiagram
    autonumber
    actor User as 用户
    participant CLI as main + input_layer + ui
    participant Core as core.DummyAgent
    participant Ctx as prompt / skills / memory* / lessons / turn_context
    participant Store as session_store + text_tokenize + stale_locks
    participant LLM as llm.LLMClient
    participant Guard as arg_guard + tool_guardrails
    participant Tools as tools/registry + tools/* + tasks + workspace

    Note over CLI,Store: 阶段 A：启动与会话准备
    CLI->>Store: clean_stale_locks() 清理已退出进程的遗留会话锁
    User->>CLI: 输入指令（可能含 >2000 字粘贴或拖拽文件/图片）
    CLI->>Core: chat(user_input)

    Note over Core,Store: 阶段 B：单轮初始化与 Prompt Cache 分段组装
    Core->>Store: 懒创建会话 + acquire_session_lock()
    Core->>Guard: reset_for_turn() / arg_guard.reset_streak()
    Core->>Ctx: reset_for_turn() + plan_gate_pending()
    Ctx->>Store: expand_query() -> FTS5 search(fts_en/fts_zh) -> 还原 snippet
    Store-->>Ctx: 候选记忆 / 历史兜底 / confirmed 教训
    Ctx->>Ctx: memory_select.select() 三道闸门 + confidence.blend()
    Core->>Core: _inject_section() 幂等刷新 history[0]<br/>(静态头 -> cwd -> workspace -> skills -> memories -> lessons -> datetime)

    Note over Core,Tools: 阶段 C：工具循环（含截断自救、确认、护栏与 /p 打断）
    loop 直到模型不再发起 tool_calls 或用户中止
        Core->>Store: repair_tool_pairing(history) 保证请求合法
        Core->>LLM: chat(messages=history, tools=tool_defs)
        LLM-->>Core: resp (content / tool_calls / finish_reason / usage)

        alt finish_reason ∈ {length, max_tokens}（响应被输出上限截断）
            Note over Core: 整批不执行 —— 不判断"切在哪条参数里"，<br/>因为响应级信号证明不了这一点。每条 tool_call 都补一条 tool 消息<br/>（配对必须完整，否则下次请求 400），然后 continue。
            Core->>Store: 补齐本批全部 tool 回复 + _persist_history()
            Core-->>Core: arg_guard.note_truncation() 记账<br/>（≥2 次时提示"换个表达方式"）
        else 未截断：正常 tool_calls 批次
            Note over Core,Guard: 参数串走正则兜底（parse_strategy="regex"）时，<br/>arg_guard.guard() 另判一次 —— 这条路径与 finish_reason 无关
            Core->>Guard: arg_guard.guard(tool_name, raw_args, parse_strategy)
            Guard->>Tools: 白名单工具才 save_partial() 写草稿至 garage/_partials/
            Guard-->>Core: 结构不完整 → 该条不执行，返回可恢复提示（达 2 次升级建议）
            loop 逐个执行通过判定的 tool_call
                Core->>Guard: tool_guardrails 检查签名（仅观察记录）
                Core->>Tools: dispatch(name, args) + 注入 _confirm
                opt 写入项目内/外或终端危险命令
                    Tools->>CLI: _confirm() 请求确认 (y/n)
                    User-->>CLI: 输入确认结果
                end
                alt 运行中用户敲 /p（或含新指令）
                    User->>CLI: 输入 "/p 改用别的方法"
                    CLI->>Tools: interrupt_probe() 触发 InterruptSignal
                    Tools->>Tasks: kill_process_tree(pid) 强杀子进程树
                    Tools-->>Core: 抛出 InterruptSignal（穿透不被吞）
                    Core->>Store: close_interrupted_tool_sequence() 补齐未完成占位
                else 工具正常返回或超时
                    Tools-->>Core: 文本结果 / _multimodal dict / [ToolDispatch] 错误
                    Core->>Guard: after_call() 累计重复/连错并按需 append_guidance()
                    Core->>Ctx: note_tool_result() 记入本轮客观账本
                    opt 工具报错（每轮上限 1 次）
                        Core->>Ctx: lessons.generate_lesson() 生成 pending 教训入库
                    end
                end
            end
        end

        opt 上下文超过阈值（window_tokens * 0.7）
            Core->>Store: compressor.compress() L1 折叠（保留头200+尾100）
            Core->>Store: archive_tool_results() 归档被折叠原文
            opt L1 后仍超标
                Core->>LLM: L2 生成增量摘要（失败重试 1 次，3 次熔断）
            end
        end
    end

    Note over Core,Store: 阶段 D：收尾、旁路学习与持久化
    Core->>Ctx: build_stop_context() 对照 _plan 与实际 runs/changed
    opt 用户存在纠错信号（has_correction_signal）
        Core->>Ctx: lessons.generate_lesson() 存为 pending 教训
    end
    Core->>Ctx: MemoryExtractor.extract_from_history() 旁路蒸馏/覆盖冲突事实
    Core->>Store: save_history() + add_usage()（同事务更新 fts_en/fts_zh）
    Core->>CLI: cleanup_files(take_round_files()) 清理本轮粘贴临时文件
    Core-->>CLI: 返回最终答复并渲染输出
```

---

## 3. 全量 36 模块职责与双向依赖矩阵

> 本矩阵基于全部 36 个源码文件的真实 `import` AST 静态分析生成，精准列出每个模块**做什么**、**依赖谁**以及**被谁依赖**（不含标准库与第三方库）。

| 层 | 模块 | 行数 | 核心职责（做什么） | 依赖谁（Imports） | 被谁依赖（Used By） |
|---|---|---:|---|---|---|
| **M1** | `main.py` | 949 | CLI 入口、参数解析、REPL 主循环与 `/` 斜杠命令路由 | `colors`, `core`, `input_layer`, `interaction_mode`, `llm`, `retention`, `session_store`, `skills_manager`, `stale_locks`, `tools`, `ui`, `workspace` | —（程序顶层入口） |
| **M1** | `input_layer.py` | 760 | `prompt_toolkit`/`stdin` 输入、大粘贴落盘、文件拖入与图片探测 | `colors`, `llm` | `core`, `main` |
| **M1** | `input_source.py` | 149 | 异步打断源抽象（`ListenerSource` / `QueueSource`）与 `/p` 解析 | 无内部依赖 | `core` |
| **M1** | `ui.py` | 589 | 线程安全输出、清屏序列过滤、`Plain`/`Line`/`Silent` 渲染与追踪 | `colors` | `core`, `main`, `stale_locks`, `tools.read_file`, `tools.terminal`, `tools.write_file` |
| **M1** | `colors.py` | 135 | 24-bit ANSI 调色常量与 `readline` `\001/\002` 宽字符包裹 | 无内部依赖 | `core`, `input_layer`, `main`, `tools.read_file`, `tools.terminal`, `tools.write_file`, `ui` |
| **M2** | `core.py` | 2568 | `DummyAgent` 主控：8 段幂等注入、工具循环、压缩/打断/学习协调 | `arg_guard`, `colors`, `compressor`, `confidence`, `input_layer`, `input_source`, `interaction_mode`, `lessons`, `llm`, `memory`, `memory_select`, `prompt`, `self_improve`, `session_store`, `skills_manager`, `tool_guardrails`, `tools`, `tools.registry`, `tools.terminal`, `turn_context`, `ui`, `workspace` | `main` |
| **M2** | `prompt.py` | 273 | 跨轮恒定静态 System Prompt 模板与 `_describe_os()` | `llm` | `core` |
| **M2** | `llm.py` | 393 | OpenAI 兼容 `LLMClient`、上下文窗口映射与缓存/本地端点判定 | 无内部依赖 | `compressor`, `core`, `input_layer`, `lessons`, `main`, `prompt`, `self_improve` |
| **M2** | `turn_context.py` | 600 | `_plan` 文件语法/判据解析与本轮客观变更/执行账本 | `workspace` | `core`, `tools.read_file`, `tools.write_file` |
| **M2** | `interaction_mode.py` | 132 | Mode A（标注不阻塞）/ Mode B（阻塞询问）状态管理与订阅广播 | 无内部依赖 | `core`, `main` |
| **M3** | `tool_guardrails.py` | 334 | 工具调用参数签名归一化、重复/连错统计与观察者引导报告 | `lessons` | `core` |
| **M3** | `arg_guard.py` | 291 | 工具参数 JSON 截断探测、草稿落盘 `garage/_partial_*` 与续写提醒 | `workspace` | `core` |
| **M4** | `session_store.py` | 1671 | SQLite 6 主表 + `fts_en`/`fts_zh`、配对自愈、会话锁与检索路由 | `text_tokenize` | `core`, `main` |
| **M4** | `compressor.py` | 431 | `ContextCompressor`：L1 工具结果折叠与 L2 LLM 滚动摘要 | `llm` | `core` |
| **M4** | `text_tokenize.py` | 197 | 中文 `jieba` 词级切分（`lru_cache`）与无库降级 | 无内部依赖 | `session_store` |
| **M4** | `stale_locks.py` | 132 | 跨平台进程存活探测（`os.kill`/WinAPI）与过期会话锁清理 | `ui` | `main` |
| **M4** | `retention.py` | 211 | 会话保留期限/上限规划、JSONL 归档导出与过期清理 | 无内部依赖 | `main` |
| **M4** | `legacy_images.py` | 184 | 历史库内嵌 `data:image` base64 导出落盘与路径改写迁移 | 无内部依赖 | —（独立维护脚本） |
| **M5** | `memory.py` | 292 | `MemoryExtractor`：查询词扩展 `expand_query` 与旁路事实蒸馏 | 无内部依赖 | `core` |
| **M5** | `memory_select.py` | 239 | BM25 归一化、三道闸门筛选（相关性/置信度/去重）与预算装填 | 无内部依赖 | `core` |
| **M5** | `confidence.py` | 168 | 结构化客观置信度公式（来源/命中/半衰期）与混合融合 `blend()` | 无内部依赖 | `core` |
| **M5** | `skills_manager.py` | 245 | `SKILL.md` YAML frontmatter 解析、前置命令检查与索引生成 | 无内部依赖 | `core`, `main` |
| **M5** | `lessons.py` | 185 | 用户纠错正则探测、工具错误判定与结构化教训生成 | `llm` | `core`, `tool_guardrails`, `tools.registry` |
| **M5** | `self_improve.py` | 245 | 故障触发判定、三层目录安全分区、四级验证门链与双保险回退 | `llm` | `core` |
| **M6** | `tools/__init__.py` | 237 | `create_default_registry()`：装配 7 个生产工具与 Schema | `tools.read_file`, `tools.read_image`, `tools.edit_file`, `tools.registry`, `tools.terminal`, `tools.web_extract`, `tools.web_search`, `tools.write_file` | `core`, `main` |
| **M6** | `tools/registry.py` | 413 | `ToolRegistry`：Schema 校验、非阻塞超时包装、`_confirm` 与统计 | `lessons` | `core`, `tools`, `tools.terminal` |
| **M6** | `tools/terminal.py` | 756 | Git Bash/`cygpath` 同源定位、PID 隔离 `cwd`、流式读取与强杀 | `colors`, `env_probe`, `tools.registry`, `tools.tasks`, `ui`, `workspace` | `core`, `tools` |
| **M6** | `tools/tasks.py` | 369 | `TaskRegistry`：跨平台进程树枚举/强杀与残留子进程报告 | 无内部依赖 | `tools.terminal` |
| **M6** | `env_probe.py` | 105 | 各平台终端编码与路径风格探测，生成 `[SHELL: ...]` 声明 | 无内部依赖 | `tools.terminal` |
| **M6** | `tools/read_file.py` | 320 | 多编码探测、乱码检查、`.docx`/`.pdf` 解析与 `plan=True` 重定向 | `colors`, `turn_context`, `ui`, `workspace` | `tools` |
| **M6** | `tools/write_file.py` | 471 | 三级安全确认、Diff 预览、`.tmp` 原子写、语法校验与计划写入 | `colors`, `turn_context`, `ui`, `workspace` | `tools` |
| **M6** | `tools/edit_file.py` | 251 | 内容定位替换（`old_string` → `new_string`，须唯一匹配）：改已有文件的局部；沿用原编码与换行 | `colors`, `ui`, `workspace` | `tools` |
| **M6** | `tools/read_image.py` | 213 | 图片校验缩放、`garage/_img/` 落盘与带防注入提示的多模态块构造 | `workspace` | `tools` |
| **M6** | `tools/web_search.py` | 120 | Tavily Search HTTP API 检索与结构化摘要格式化 | 无内部依赖 | `tools` |
| **M6** | `tools/web_extract.py` | 120 | URL 网页抓取、HTML 清洗与正文长度截断 | 无内部依赖 | `tools` |
| **M6** | `tools/screenshot.py` | 67 | 预留平台截图工具占位（当前未实现、未注册） | 无内部依赖 | —（未接入） |
| **M6** | `workspace.py` | 224 | `garage/` 临时工作区路径解析、安全边界判定与计划会话绑定 | 无内部依赖 | `arg_guard`, `core`, `main`, `tools.read_file`, `tools.read_image`, `tools.terminal`, `tools.write_file`, `turn_context` |

---

## 4. 各层模块核心秘密与实现细节

### M1 入口与人机交互层（对应 MIS §5.3）

| 模块 | 隐藏的秘密（Secret） | 关键常量与内部实现机制 |
|---|---|---|
| `main.py` | CLI 参数解析与斜杠命令路由 | 启动先清死锁再建 Agent；命令分发后统一在 `finally` 释放会话锁并清理临时文件。会动数据的命令走"计划 → 注入 `confirm` → 执行"三段式（`run_archive_command` 是范例：`confirm` 由参数传入，逻辑可测）。**两段内联逻辑已提到模块级**（它们是 `main.py` 里唯一碰协议不变量的地方）：`tool_block_indices(history, idx)` —— 按 `tool_calls` 整组增删（只删一半会留孤儿 → 400）；`delete_session_command(agent, session_id)` —— 删当前会话必须先 `delete_session` 再 `reset`。 |
| `input_layer.py` | 输入后端、大段粘贴与拖拽识别 | `PASTE_CHAR_THRESHOLD=2000` 转存 `_paste/`；`INLINE_RATIO=0.15` 控制内联 vs 工具读取建议。 |
| `input_source.py` | 异步打断信号来源抽象 | `INTERRUPT_PREFIXES=('/p', '、p', '／p', '＼p', '。p')`；`ListenerSource` / `QueueSource` 屏蔽运行与测试差异。 |
| `ui.py` | 线程安全输出、渲染后端与追踪 | `Message` 事件模型；模块级锁 + `_CLEAR_SEQS` 过滤；`DUMMY_OUTPUT_TRACE=1` 记录追踪。 |
| `colors.py` | 真彩色 ANSI 与 `readline` 光标隔离 | 按 `_HAS_READLINE` 决定 `paint_prompt()` 是否包裹 `\001/\002`。 |

### M2 核心编排与上下文组装层（对应 MIS §1）

| 模块 | 隐藏的秘密（Secret） | 关键常量与内部实现机制 |
|---|---|---|
| `core.py` | 工具循环、分段注入与旁路触发 | `_inject_section()` 按 `\n\n` 边界幂等替换；工具报错反射上限 `MAX_TOOL_ERROR_REFLECTIONS_PER_TURN=1`。 |
| `prompt.py` | 静态模板与跨平台环境声明 | `build_system_prompt()` 进程内恒定，禁用动态时间保护 KV-Cache。 |
| `llm.py` | OpenAI 兼容协议与窗口/缓存统计 | `DEFAULT_WINDOW_TOKENS=128000`；`extract_cached_tokens()` 兼容 OpenAI 与 DeepSeek 字段。 |
| `turn_context.py` | 计划语法解析与客观运行账本 | `MAX_RUNS=12`、`MAX_DIGEST=160`；识别 `命令:`/`量:`/`计数:` 判据与完成标记。 |
| `interaction_mode.py` | Mode A/B 策略与订阅广播 | 默认 `MODE_A='a'`，切换 `MODE_B='b'` 通知所有 `subscribe()` 回调。 |

### M3 护栏与参数防护层（对应 MIS §2）

| 模块 | 隐藏的秘密（Secret） | 关键常量与内部实现机制 |
|---|---|---|
| `tool_guardrails.py` | 重复签名归一化与连错旁注规则 | `exact_failure_report_after=6`、`no_progress_report_after=6`；仅出旁注报告不硬拦截；按轮清零。 |
| `arg_guard.py` | 参数截断识别与半截草稿恢复 | 跳过 `EDGE=200` 边界存至 `garage/_partial_*.txt`（最多 `MAX_PARTIALS=20` 份）；连续 `2` 次升级提示。 |

### M4 持久化、检索与压缩层（对应 MIS §3）

| 模块 | 隐藏的秘密（Secret） | 关键常量与内部实现机制 |
|---|---|---|
| `session_store.py` | SQLite Schema、FTS5 路由与配对自愈 | 6 主表 + `fts_en`/`fts_zh`；混合检索拆段、回表还原无空格原文（`message` 限定 `session_id` + `sequence`）；`repair_tool_pairing()` 幂等修复。**英文片段同时查两张表**：`fts_en` 存原文（精确短语）、`fts_zh` 存 dual 输出（驼峰子词），并集去重。 |
| `compressor.py` | 两级压缩策略（L1 折叠 + L2 摘要） | 阈值 `0.7 * window_tokens`；L1 保护最近 `6` 轮并截留头 `200` + 尾 `100` 字归档原文；L2 失败重试 `1` 次、连续 `3` 次熔断。 |
| `text_tokenize.py` | 中文分词 + 英文标识符 dual 输出 | `@lru_cache` 加速 `jieba` 分词；缺库时 `tokenize()` 原样返回不报错。英文段输出「原文 + 驼峰拆开副本」（`HiberbootEnabled Hiberboot Enabled`）—— porter 切不开驼峰，原文保住完整标识符、副本让子词可查（子词 R@5 0.373→0.700）；`split_identifier()` 只拆驼峰两条规则（`([a-z])([A-Z])` 与 `([A-Z]+)([A-Z][a-z])`），**数字不拆**（拆了 `YL-R1B` 会成 `YL-R 1 B`）。 |
| `stale_locks.py` | 跨平台进程存活探测与清理 | `_GRACE_SECONDS=60` 保护期内不删新锁。 |
| `retention.py` | 冷会话归档导出与过期清理 | `RETENTION_DAYS=180`、`MAX_SESSIONS=500`、`ARCHIVE_DAYS=30`；默认 `apply=False` dry-run。 |
| `legacy_images.py` | 历史内嵌 base64 图片导出迁移 | 导出至 `_img/` 并改写 `messages.payload` 引用；默认 dry-run。 |

### M5 记忆、技能与自主学习层（对应 MIS §4）

| 模块 | 隐藏的秘密（Secret） | 关键常量与内部实现机制 |
|---|---|---|
| `memory.py` | 查询扩展与旁路事实蒸馏 | `MAX_FACT_CHARS=120`；校验 `source`；支持 `replace_id` 原位更新冲突记忆。 |
| `memory_select.py` | 三道闸门筛选与预算装填 | `DROP_RANGE=6.0`、`MIN_RELEVANCE=0.3`、`MIN_CONFIDENCE=0.5`、`NEAR_DUP_RATIO=0.8`、`BUDGET_CHARS=400`、`MAX_ITEMS=8`。 |
| `confidence.py` | 结构化客观置信度与混合公式 | `MODEL_WEIGHT=0.8` 偏重结构分；范围 `[0.3, 0.95]`，`model_inferred` 封顶 `0.7`。 |
| `skills_manager.py` | `SKILL.md` 解析与技能生命周期 | `MAX_SKILLS=15`；`shutil.which` 查前置命令；紧凑单行索引注入。 |
| `lessons.py` | 纠错信号探测与教训生成 | `CORRECTION_PATTERNS` + `is_tool_error()`（排除 `NOOP_MARKERS`），默认生成 `pending` 教训。 |
| `self_improve.py` | 故障阈值、三层分区与四级门链 | `calls>=3` 且 `errors/calls>0.30`；封锁 `.git`/项目外；`verify_change()` 四级门链 + `.bak`/`git checkout` 双回退 + `self-improve.jsonl`。 |

### M6 工具执行与环境支撑层（对应 MIS §5.1 & §5.2）

| 模块 | 隐藏的秘密（Secret） | 关键常量与内部实现机制 |
|---|---|---|
| `tools/__init__.py` | 默认工具装配清单与 Schema | 装配 `terminal`、`read_file`、`write_file`、`edit_file`、`read_image`、`web_search`、`web_extract`。 |
| `tools/registry.py` | 非阻塞超时、确认注入与统计 | `ThreadPoolExecutor(1)` 在 `finally` 调 `shutdown(wait=False, cancel_futures=True)`；`InterruptSignal` 原样重抛。 |
| `tools/terminal.py` | Git Bash/`cygpath`、PID 隔离 `cwd` | `DEFAULT_TIMEOUT=120`、`MAX_TIMEOUT=600`；`dummy-terminal-cwd-<pid>.txt`；`_safe_cwd()` 逐级回退；流式 `read1()` + 强杀进程树。 |
| `tools/tasks.py` | 跨平台进程树强杀与残留审计 | Windows `taskkill /F /T` / POSIX `killpg`；`format_lingering_report()` 汇报未退出子进程。 |
| `env_probe.py` | 平台终端编码与路径习惯声明 | 生成单行 `[SHELL: ...]` 提示。 |
| `tools/read_file.py` | 多编码探测、乱码检查与办公文档 | `utf-8-sig` → `utf-8` → `gb18030`/`gbk`；支持 `.docx`/`.pdf` 与 `plan=True` 重定向。 |
| `tools/write_file.py` | 原子写、Diff 确认与计划收口 | 三级路径确认；`.tmp` + `os.replace()`；`.py` 语法校验；`plan=True` 写 `_plan_<id[:8]>.md`；读旧内容走 `_read_existing()`（`_try_decode`，GBK 可读）。 |
| `tools/read_image.py` | 图片缩放、隔离落盘与防注入块 | `MAX_SIDE=1568`、`JPEG_QUALITY=85`、`garage/_img/`；附加 `UNTRUSTED_NOTE`。 |
| `tools/web_search.py` | Tavily Search HTTP 协议封装 | 读取 `TAVILY_API_KEY`，默认 `limit=5`。 |
| `tools/web_extract.py` | 网页正文抓取与长度截断 | 剥离脚本样式并按 `char_limit=10000` 截断。 |
| `tools/screenshot.py` | 预留截图工具占位 | 未实现、未注册。 |
| `workspace.py` | `garage/` 边界与计划会话绑定 | 相对路径默认映射 `garage/`；`set_plan_session()` 共享计划文件绑定。 |

---

## 5. 需求 ↔ 模块可追溯矩阵

| SRS 需求 | 核心实现模块 | 关键契约与机制落地（对应 MIS） |
|---|---|---|
| **FR-1** 核心对话循环与配对收口 | `core`, `session_store`, `input_source`, `llm` | `DummyAgent.chat()`, `repair_tool_pairing()`, `close_interrupted_tool_sequence()`, `InterruptSignal` |
| **FR-2** 工具执行、超时与安全边界 | `tools/registry`, `tools/terminal`, `tools/tasks`, `tools/write_file`, `tools/edit_file`, `tools/read_file`, `tools/read_image`, `tools/web_*`, `arg_guard`, `tool_guardrails`, `env_probe`, `workspace` | `ToolRegistry.dispatch()` 非阻塞超时、`kill_process_tree()`、三级路径确认、原子写、`arg_guard.guard()`、`ToolCallGuardrailController` |
| **FR-3** 压缩与多进程持久化 | `compressor`, `session_store`, `stale_locks`, `retention`, `legacy_images` | `ContextCompressor.compress()`（L1/L2）、`tool_result_archive`、`acquire_session_lock()` + `clean_stale_locks()` |
| **FR-4** FTS5 检索与跨会话记忆 | `session_store`, `text_tokenize`, `memory`, `memory_select`, `confidence` | `fts_en`/`fts_zh` 双表、`search()` + `_restore_snippets()`、`MemoryExtractor`、`memory_select.select()`、`confidence.blend()` |
| **FR-5** 技能、教训与自我改进 | `skills_manager`, `lessons`, `self_improve`, `core` | `build_skills_index()`、`generate_lesson()`、`verify_change()` 四级门链、`rollback_file()`、`append_improve_log()` |
| **FR-6** 主动规划、模式与 I/O | `turn_context`, `interaction_mode`, `input_layer`, `ui`, `colors` | `plan=True` 协议、`TurnContext`、`interaction_mode.set()`、`input_layer` 粘贴/拖放、`UI` 渲染器 |
| **FR-7** CLI 命令与可观测性 | `main`, `llm`, `ui`, `core` | 斜杠命令路由、`trace_output()`、`format_usage_line()`、`logs/self-improve.jsonl` |
| **NFR-1** Prompt Cache 稳定性 | `core`, `prompt` | `DummyAgent._inject_section()` 幂等区块替换、`build_system_prompt()` 静态头部 |
| **NFR-2 ~ NFR-5** 性能/兼容/测试 | `tools/registry`, `tools/tasks`, `tools/terminal`, `session_store`, `pytest.ini`, `tests/conftest.py` | 进程隔离 `_CWD_FILE`、`cygpath` 同源定位、`fast_tools` 替身、`timing` marker |

---

## 6. 模块演化与结构债提示

1. **`core.py`（2568 行）与 `session_store.py`（1671 行）**：均已超过项目内 `architecture-review.md` 设定的 1500 行警戒线（`core.py` 直接依赖 22 个内部模块）。后续接入 Cron/Gateway 前，宜从 `core.py` 拆出 `injections.py`（system 分段注入）、`interrupt.py`（打断监听）及 `/improve` 闭环编排，并为 `SessionStore` 抽取统一连接上下文辅助函数。
2. **未接入/占位模块**：`tools/screenshot.py` 仍为占位实现；`legacy_images.py` 目前无上游直接引用（独立离线迁移工具），`retention.py` 仅在 `main.py` 中有接口引用尚未暴露为完整定期清理任务。
