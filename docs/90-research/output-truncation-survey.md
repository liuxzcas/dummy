# 大模型输出截断（`max_tokens`）防护与恢复机制调研

> **调研日期**：2026-12-14  
> **调研背景**：`dummy` 在调用 `write_file`、`terminal` 等携带长文本参数的工具时，一旦触发模型输出上限（`max_tokens` / `finish_reason="length"`），不仅会导致 JSON 参数截断、关键参数（如 `path`）丢失，还可能引发无休止重试或半成品写入。本文梳理 `dummy` 现状、业界成熟 Coding Agent 的解决方案，以及适配 `dummy` 架构原则的落地建议。  
> **信息源说明**：本文所引资料按来源性质明确区分——**① 官方 API 文档**（OpenAI / Anthropic）、**② 开源项目实现与 Issue/Release 记录**（Codex CLI / Cline / Aider）、**③ 商业产品技术介绍**（Cursor Fast Apply，属厂商页面单方面宣称，未独立验证其内部模型精度）。

---

## 1. 问题根因：为什么 Agent 工具调用对输出截断如此敏感？

1. **硬输出上限约束**：主流兼容 OpenAI 协议的模型通常存在显式或隐式输出上限（例如 `deepseek-chat` 常见 `max_tokens=8192`；开启推理模式的模型还会把思维链 token 计入输出配额）。
2. **JSON 转义导致 Token 膨胀（30%–100%+）**：标准 Function Calling 要求所有参数打包为合法 JSON 字符串（`tool_calls[].function.arguments`）。多行代码、换行符（`\n`）、双引号（`\"`）、反斜杠（`\\`）和中文引号在分词器中往往被拆成更多零碎 token，同时一旦中途截断，未闭合的字符串或花括号会导致整包 `json.loads()` 报语法错误。
3. **关键短参数被长 `content` 挤掉**：若模型先输出 `content` 再输出 `path`，截断发生时 `path` 根本还没生成，工具调用不仅残缺而且连目标路径都丢失。
4. **“静默抢救 JSON”的次生灾难**：若运行时采用 `partial-json` / `dirtyjson` / 正则抢救等容错解析自动闭合括号与引号，会把**截断一半的代码当成完整内容写进文件**，或者把数字/列表裁半（如 `12000` 变成 `120`），造成比直接报错更难排查的静默损坏。

---

## 2. `dummy` 现有机制与痛点诊断

截至 `main`（`568e7a6` 之后含 2026-12-13/14 补丁）：

| 机制模块 | 当前做法 | 仍存在的痛点 |
|---|---|---|
| `core.py`（`last_truncated` 拦截） | 检测到 `finish_reason == "length"` 时整批拒收 `tool_calls`，给每个 `tool_call_id` 补齐统一截断说明并 `continue`，防止半截执行或配对破坏。 | **止损但不省钱**：整批丢弃后模型必须从头再输出一次，若不换策略极易反复撞上限。 |
| `arg_guard.py`（证据保全） | 对 JSON 解析失败的白名单工具（目前仅 `write_file`）把残缺原文落盘到 `garage/_partials/`（上限 20 份），提示断点尾部（200 字）与缺键信息；`note_truncation()` 累计连续截断，达 2 次时升级提示“换个写法”。（注：`terminal` 截断已被 `last_truncated` / `guard()` 拦住；`TOOLS_WITH_PARTIAL` 仅控制“是否落证据文件”，`terminal` 重写命令比读 partial 更直接。） | `finish_reason == "length"` 拦截路径和 `guard()` 的证据落盘路径尚未完全打通：前者能拦住执行并计入连续截断，但目前未把已生成的前半段有效行拆出来供模型低成本续写。 |
| `tools/write_file.py` | 默认 `mode="overwrite"` 整文件覆盖；虽提供 `mode="line"`，但要求模型精确指定起止行号。 | 模型极不擅长数绝对行号，导致改几行代码也倾向用 `overwrite` 整文件重写，或退化到用 `terminal` 跑 `cat << 'EOF'` 偷渡长文本，继续撞截断。 |

---

## 3. 业界成熟产品的解决思路

### 3.1 路线一：从源头减重 —— 用局部 Diff / 搜索替换替代整文件重写

- **Claude Code（`Edit` vs `Write` 分离）** *(来源：官方工具使用实践与社区工程文档)*
  - **做法**：明确把“新建/极短覆盖（`Write`）”与“修改已有文件（`Edit`）”拆成两个工具；`Edit` 只传极小的 `old_string` → `new_string` 精确匹配替换，并在项目指令（`CLAUDE.md`）中禁止对长文件使用整文件 `Write`。
  - **收益**：把单次工具输出从几千 token 压到几十~几百 token，从根源避免触碰 `max_tokens`。

### 3.2 路线二：绕开 JSON 封装 —— Freeform 工具与正文代码块

- **OpenAI Codex CLI（Freeform `apply_patch`）** *(来源：OpenAI 官方文档 & Codex CLI 开源实现)*
  - **做法**：在 Responses API 中把 `apply_patch` 注册为 **freeform custom tool**（结合 Lark grammar 语法约束），模型直接输出原始多行补丁（`*** Begin Patch ... *** Update File ... *** End Patch`），不再塞进 JSON 字符串。
  - **收益**：**彻底消除 JSON 转义开销与引号漏转义错误**；即便出现半截输出也不会被外层 JSON 语法一票否决。
  - **已知陷阱**：若模型习惯性地在 freeform 外再套一层 `{"input": "..."}` 或 Markdown 代码围栏，会导致补丁解析器首行校验失败并反复死循环（Codex CLI Issue 中已记录，需在解析前剥离误套信封）。
- **Aider（`SEARCH/REPLACE` 与 `udiff` 正文块）** *(来源：Aider 开源实现)*
  - **做法**：不强依赖 OpenAI Function Calling JSON，而是让模型直接在普通 `assistant` 回复正文里输出带分隔符的代码/Diff 块，本地确定性解析应用并配合 Git 保护。
  - **收益**：天然免除 JSON 转义，且通用兼容所有只支持标准 Chat Completions 的模型。

### 3.3 路线三：严禁静默修补截断 JSON —— 响应级硬拒收

- **Anthropic 官方指南 & Cline v3.0.54+** *(来源：Anthropic API 文档 & Cline 开源 Release/Issue)*
  - **做法**：Anthropic 文档明确指出 `stop_reason == "max_tokens"` 伴随的残缺 `tool_use` 绝不能当作合法调用执行，应丢弃并提高 `max_tokens` 重试；Cline 在 v3.0.54+ 也专门修复了流式解析器“自动闭合未结束字符串并静默覆盖文件”的缺陷，改为只要遇到未正常闭合的 JSON 参数或 `length` 截断即直接拒收并要求重发。
  - **对比**：`dummy` 在 `core.py` 中的 `last_truncated` 拦截已落实了这一底线原则。

### 3.4 路线四：轻量合并模型与两阶段协议

- **Cursor（Speculative Edits / Fast Apply）** *(来源：Cursor 官方文档与技术博客，属厂商单方面宣称)*
  - **做法**：主模型只输出带 `// ... existing code ...` 省略占位符的骨架变更，再由专门的轻量高速模型（Fast Apply）在本地/服务端将片段合并进原文件。
  - **特点**：大幅减少主模型输出 token，但需要额外维护一套合并模型/服务，架构复杂度较高。
- **两阶段 / 分块写入协议** *(来源：API 厂商通用工程最佳实践)*
  - **做法**：将长写入拆为 `write_file(..., mode="overwrite")`（前段）+ `write_file(..., mode="append")`（后续块），或先传轻量元数据、再以非 JSON 转义正文传内容。

---

## 4. 横向方案对比

| 方案 | 抗截断效果 | 省 Token 程度 | 对通用模型兼容性 | 在 `dummy` 的改造成本 |
|---|---|---|---|---|
| **新增 `edit_file(old_str, new_str)`** | ★★★★★（极高） | ★★★★★ | ★★★★★（纯 JSON，无特殊 API 依赖） | 低（无需改核心循环） |
| **Freeform `apply_patch`（无 JSON）** | ★★★★★ | ★★★★★ | ★★☆☆☆（依赖 Responses API / Lark 或正文解析） | 中 |
| **响应级 `length` 硬拒收（现状）** | ★★★☆☆（防损坏但未减体积） | ★☆☆☆☆ | ★★★★★ | 已实现 |
| **`arg_guard` 断点前缀续写** | ★★★★☆ | ★★★★☆ | ★★★★★ | 低-中（复用 `_partials` + `append`） |
| **Fast Apply 专用合并小模型** | ★★★★★ | ★★★★☆ | ★★★☆☆（需额外模型调用） | 高 |

---

## 5. 针对 `dummy` 的落地优先级建议

遵循 `dummy` “**代码只提供客观事实与协议边界，语义决策归模型**”的核心原则，建议按如下顺序演进：

1. **P0（最治本）：增加独立的 `edit_file` 工具（`old_str` → `new_str` 精确替换）**
   - 替代模型不擅长的 `write_file(mode="line")`。要求 `old_str` 在目标文件中唯一匹配（不唯一或找不到时如实返回上下文错误，不替模型猜位置）。
   - 在工具说明与 `prompt.py` 中明确：**修改已有文件一律优先用 `edit_file`；`write_file(overwrite)` 仅用于新建或小文件（建议单次 ≤150 行），长文件需分段 `append`**。
2. **P1（封堵逃生通道）：在 `terminal` 提示中禁止用 heredoc 写大文件**
   - 引导模型不要用 `terminal` 跑 `cat << 'EOF' > ...` 绕过文件工具写大文件；一旦被 `last_truncated` / `guard()` 拦下，提示其改用 `edit_file` 或分段 `write_file`，避免长脚本反复撞输出上限。
3. **P2（升级 `arg_guard` 续写能力）：打通 `last_truncated` 与已生成前缀的复用**
   - 当 `write_file` 因 `length` 截断时，从残缺参数中确定性提取目标 `path` 与最后一个完整换行符前的文本落盘到 `garage/_partials/`，并在截断提示中告知模型：**“已提取前 N 行完整内容至 `_partials/...`，请 `read_file` 核对断点后，先写前半段再用 `mode='append'` 续写剩余部分”**（由模型确认后再写，不自动落半成品到目标路径）。
4. **P3（Schema 参数排布优化）**
   - 在工具 JSON Schema 中将短关键字段（`path`、`mode`）置于 `content` 之前，并在参数说明中提示先输出短字段，降低截断时连 `path` 一并丢失的概率。
