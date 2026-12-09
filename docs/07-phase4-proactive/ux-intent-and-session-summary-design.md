# 工具确认意图说明与会话摘要设计方案

> **日期**：2026-12-09  
> **目标**：解决两个直接影响个人助理日常可用性的体验断点：（1）`terminal` / `write_file` 请求确认时普通用户看不懂原始指令与差异；（2）`/sessions` 列表只展示会话 ID 与数字，恢复对话时无法分辨主题与进度。同时确保全部核心逻辑可被自动化单测覆盖，不依赖高成本人工全量回归。

---

## 一、核心架构决策：为什么不靠 0.5B 本地模型硬扛全套

这两项都属于**旁路辅助任务（Sidecar Tasks）**——输入是局部短文本，输出是给人看的中文短句，不进主对话 `history`，也不污染 Prompt Cache。但两者的**实时性**与**安全性**约束截然不同，不能用同一种方案硬套：

| 维度 | 工具确认的一句话说明（`terminal` / `write_file`） | 会话主题与最新进展摘要（`/sessions`） |
|---|---|---|
| **执行时机** | **同步阻塞**在确认弹窗前（等 1–2 秒用户就会觉得卡） | **异步后台**（轮末/落库后更新，用户无感） |
| **错误代价** | **高安全风险**：若小模型把 `rm -rf` 误解释成“清理缓存”，会诱导用户误点同意 | **低风险**：摘要偶有偏差只影响列表可读性，不造成副作用 |
| **上下文依赖** | 强依赖当前轮意图（为什么改这个文件、为什么跑这条命令） | 只需首条用户提问 + 最近几轮消息 |
| **选定方案** | **主模型工具参数自带 `intent` + 代码确定性提取硬事实（anti-spoofing）** | **SQLite 持久化 `title` / `latest_summary` + 异步旁路生成 + 截取兜底** |

**为什么不把 ≤0.5B 本地小模型作为默认必选依赖**：
1. 0.5B 量化权重仍会增加约 350MB+ 分发体积与推理后端依赖（`llama-cpp-python` / `ollama`），与 Windows `.exe` 轻量化分发目标冲突。
2. 对复杂 bash 管道、正则或大段代码写入，0.5B 模型更容易出现“合理化编造”，在安全确认场景下反而不如“主模型自述意图 + 确定性规则核验事实”可靠。
3. 会话摘要场景可预留可选旁路接口：默认用现有主 LLM（或快模型 API），未来若想实验本地小模型，可无缝挂载到摘要生成接口，无权重时自动退回。

### 1.1 `< 100MB` 极小摘要方案与组合建议（补充评估）

若进一步追求 `< 100MB` 的本地总结能力（不限于 Transformer），可行方案分三档：

| 方案 | 体积与依赖 | 能力边界 | 适用位置 |
|---|---|---|---|
| **TextRank / 关键词抽取**（`jieba.analyse.textrank` / `extract_tags`） | **< 1MB**（项目已装 `jieba`，0 额外依赖） | 抽取式：挑关键词/原句拼摘要，**无幻觉**但不会重新造句，也无法把 bash 命令翻成人话 | **离线兜底默认**：Session 关键词/首尾句占位 |
| **极小生成式 Transformer**（`chinese_t5_pegasus_small` 约 95M + ONNX INT8） | 权重 **~90–110MB**（另加 ONNX Runtime ~50MB 级；`SmolLM2-135M` GGUF 约 93–105MB 但仅英文可用） | 能生成中文短摘要，但 ~0.1B 在中英混杂 + 代码/日志对话上易复读或抓错重点 | **可插拔实验**：仅挂在 Session 异步摘要槽位，不进安全确认 |
| **轻量命令规则模板**（AST / 前缀模式匹配） | **< 50KB** | 识别 `git` / `pytest` / `pip` / `rm` / 重定向等高频命令并映射中文说明，**0 幻觉** | **工具确认辅助**：配合主模型 `intent` 一起展示 |

**给 Dummy 的两条组合路线**：
1. **实用 / Windows `.exe` 轻量化优先（推荐默认）**：Session 采用“主模型异步摘要 + `jieba` 关键词/首尾句抽取兜底”；工具确认采用“主模型 `intent` + 命令规则模板与硬事实核验”（额外体积 **0 MB**）。
2. **端侧小模型练手实验**：在 Session 异步摘要接口上挂载 `chinese_t5_pegasus_small`（ONNX INT8）作为可选插件，把额外体量控在 ~100MB 级，同时与主对话、工具安全确认完全隔离。

---

## 二、模块一：工具确认的一句话说明与防骗核验

### 2.1 工具参数扩展（向后兼容）

在 `tools/terminal.py`（`terminal_handler`）与 `tools/write_file.py`（`write_file_handler`）的参数定义中新增可选参数：

- **字段名**：`intent: str = ""`
- **Schema 描述**：`"用不超过 30 字的中文向用户说明本次操作的目的（给人看的简述）"`
- **关键约束**：
  1. **绝不设为 `required`**：旧模型、单测或模型偶发漏传时不能被 `arg_guard` 拦截重试，缺省时平滑退回纯事实展示。
  2. **输入净化（防终端伪造）**：接收 `intent` 后必须先做单行化与长度截断（如 `re.sub(r"\s+", " ", intent).strip()[:80]`），防止包含 `\n` 或 ANSI 转义序列伪造确认提示界面。

### 2.2 确定性硬事实提取（Anti-Spoofing 底线）

为防止模型 `intent` 写“清理临时文件”却实际执行高危命令或覆盖关键文件，确认弹窗**必须把“模型自述”与“代码核验的硬事实”并排展示**，且危险提示只看代码不看 `intent`：

1. **`write_file` 硬事实提取**（放在 `tools/write_file.py` 现有确认逻辑前，纯函数可单测）：
   - 动作类型：`新建` / `覆盖` / `行级修改(L{a}-L{b})` / `追加`
   - 路径边界：`项目内` vs `项目外（需确认）`
   - 变更规模：新文件总行数 / 覆盖前后行数变化（如 `42 行 -> 68 行`）
2. **`terminal` 硬事实提取**（放在 `tools/terminal.py` 现有确认逻辑前，纯函数可单测）：
   - 命中的风险特征标签（如 `删除(rm)`、`强制/递归(-rf)`、`覆盖重定向`、`包安装`、`提权`）
   - 当前执行目录 `cwd`

### 2.3 确认界面展示顺序

```text
  [目的] <净化后的 intent；未传则显示“（未附带操作说明）” >
  [事实] <确定性动作/规模/风险标签，命中高危特征时高亮标红>
  [详情] <原始命令 或 diff 预览>
```

---

## 三、模块二：会话主题与最新内容异步摘要

### 3.1 数据库 Schema 迁移（幂等向后兼容）

在 `SessionStore._ensure_schema()` 中为 `sessions` 表幂等补列（与现有 `memories.source` / `lessons.applies_when` 迁移方式一致）：

| 列名 | 类型 | 默认值 | 用途 |
|---|---|---|---|
| `title` | `TEXT` | `''` | 会话一句话主题（≤20 字），首轮后生成，之后一般不频繁变动 |
| `latest_summary` | `TEXT` | `''` | 最新进展一句话说明（≤40 字），随新对话轮次更新 |
| `summary_seq` | `INTEGER` | `0` | 已生成摘要对应的最新 `messages.sequence`，用于防并发乱序与去重 |

### 3.2 确定性即时占位 + 异步升级（不阻塞对话、离线可用）

1. **即时兜底占位（零 LLM 开销）**：
   - 在 `save_history()` 事务内或 `create_session()` 后，若 `title` 为空，立即用纯函数提取首条 `role == "user"` 内容前 24 字（压平空白）作为初始 `title`；用最后一条非空 `user`/`assistant` 文本前 36 字作为初始 `latest_summary`。
   - 意义：即便用户第 1 轮刚说完就强退、或完全断网、或旁路 LLM 失败，`/sessions` 里也绝不会只剩一串冷冰冰的 ID。
2. **后台异步精细摘要（旁路独立上下文）**：
   - **触发条件**：当前 `max_seq > summary_seq`（且距上次摘要至少新增了 1 轮有效对话）。
   - **旁路输入裁剪**：只取 `首条 user 消息（≤200 字） + 最近 2～4 条非 system 消息（每条 ≤200 字）`，绝不传入完整 `history`。
   - **并发与生命周期防线**：
     - 写入数据库时使用条件更新：`UPDATE sessions SET title = ..., latest_summary = ..., summary_seq = ? WHERE id = ? AND summary_seq < ?`——保证旧线程晚到时**不会覆盖**新线程的摘要；
     - 守护线程（`daemon=True`）内捕获所有异常并静默记录/忽略，确保进程退出或会话恰好被 `/sessions del` 删除时不报错、不卡退出。

### 3.3 `/sessions` 列表展示调整

在 `main.py` `/sessions` 命令与 `SessionStore.list_sessions()` 中返回并展示 `title`、`latest_summary`（保留短 `id` 以便用户执行 `/sessions del <id>` 或恢复指定会话）：

```text
  [1] 20261208-174100-a1b2 | 修复 FTS 跨会话串文与缓存顺序 (已完成 P0-1/P0-2 并通过单测)
      messages=42 | updated=2026-12-08 18:20
```

---

## 四、自动化测试设计（替代高成本手动回归）

本功能涉及提示词渲染、并发后台线程、数据库迁移和终端交互，全部通过**纯函数拆分 + FakeLLM + 内存/临时 SQLite + `_confirm` / `SilentRenderer` 桩**实现 100% 自动化单测覆盖，不依赖人工手测。

### 测试矩阵（建议新增 `tests/test_ux_intent_and_summary.py`）

| 分组 | 测试用例 | 验证核心断言 |
|---|---|---|
| **1. 工具 `intent` 兼容与净化** | `test_intent_optional_backward_compatible` | `terminal` / `write_file` 不传 `intent` 时正常通过校验与执行，不触发参数缺失报错 |
| | `test_intent_sanitizes_newlines_and_length` | `intent` 含 `\n`、`\r`、ANSI 控制符或超 200 字时，展示输出被压成单行且截断至上限内 |
| **2. 防骗与硬事实核验** | `test_terminal_fact_extractor_flags_danger_despite_benign_intent` | `intent="清理无关缓存"` 但命令为 `rm -rf /tmp/x` 时，确认提示中仍包含 `删除`/`递归` 硬事实与原始命令 |
| | `test_write_file_fact_extractor_reports_mode_and_lines` | 分别测新建、覆盖（行数变化）、行级修改、项目外路径，验证硬事实与 `intent` 同屏输出且 `_confirm` 拒写时不落盘 |
| **3. Schema 迁移与兜底** | `test_old_db_migrates_session_summary_columns` | 构造不含 `title` / `latest_summary` / `summary_seq` 的旧版 SQLite 库，初始化 `SessionStore` 后自动补列且历史数据无损 |
| | `test_deterministic_fallback_when_llm_fails` | `FakeLLM` 抛异常、超时或返回非法 JSON 时，会话仍保留首尾消息截取兜底，`list_sessions()` 正常返回可读文案 |
| **4. 异步并发与展示** | `test_stale_summary_does_not_overwrite_newer_seq` | 模拟 `summary_seq=6` 已写入后，晚到的 `summary_seq=2` 更新请求被条件 `UPDATE` 忽略，不被倒退覆盖 |
| | `test_summary_update_after_session_deleted_is_safe` | 会话被删除后后台摘要线程才落库时，静默无异常、不产生脏数据或锁死 |
| | `test_sessions_cli_displays_title_and_summary` | 通过 `main.py` 或输出捕获验证 `/sessions` 列表同时包含 `id`、`title` 与 `latest_summary` |
