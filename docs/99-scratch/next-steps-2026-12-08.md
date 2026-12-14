# Dummy Agent 全面体检与近期工作建议（2026-12-08）

> **⚠️ 本文已不是待办入口（2026-12-14 整理）。**
> 要看「接下来做什么」→ 去 [`NEXT-STEPS.md`](./NEXT-STEPS.md)。
> 本文保留作**依据**：12-08 的体检结论与 P0/P1/P2 的原始论证。
> 状态：P0 已全部完成（§三）；P1/P2 中有些已做完、有些仍未动 —— 以 NEXT-STEPS 为准。

> **目的**：面向“学习 AI Agent 工程实践”与“打造趁手个人助理”双重目标，对当前代码库、文档与实测运行状态做一次系统体检，并给出可直接落地的近期行动清单。
>
> **测试基准**（**2026-12-11 复核**，commit `7f0ff46`）：`python -m pytest tests/ --ignore=tests/manual -q` → **1007 passed, 1 xfailed**（串行 ~150s；并行 `-n 8 -m "not timing"` ~52s）。
> 原文写的是（2026-12-08，`d29031b`）973 passed —— P0 与测试提速完成后已失效，此处更新。
>
> **本文件的状态**：P0 全部完成（见 §三）。P1/P2 仍为待办，其中数条仍未动。
> 另有一处本文自身的判断被实测推翻，见 §二 的「勘误」。

---

## 一、总体判断：值得保留的底座 vs 当前卡点

### 1.1 应该坚定保留的工程优势
1. **成熟的核心边界原则**：经过 Phase 4 架构反转后确立的“协议合法性归代码，危险操作确认归人，语义判断归模型；代码只补齐缺失事实”（见 `docs/00-overview/design-zh.html` §2、`docs/91-experiences/verification-gate-rollback-star.md`），已在 `turn_context.py`、`arg_guard.py`、`tool_guardrails.py` 稳定落地。
2. **数据与实验驱动的迭代纪律**：例如用中文版 LoCoMo（698 条纯文本查询）+ 34 条真实记忆证伪 FTS5 `trigram` 的中文 2 字词盲区，切换至 `jieba` 分词（`text_tokenize.py`）；用真实查询标定 `bm25 / log(N+1)` 门槛与三道闸门（`memory_select.py`、`confidence.py`）。
3. **扎实的底层防御**：`repair_tool_pairing()` / `close_interrupted_tool_sequence()` 单点收口、`terminal.py` + `tasks.py` 跨平台进程树强杀与 `read1()` 管道防死锁、`read_image.py` 图片落盘不入库等。

### 1.2 当前主要短板（2026-12-11 更新）

> 原文这里列了 8 个“已定位的真 Bug”，**12-08 已全部修完并推送**（P0，见 §三）。
> 下面换成本轮做完之后仍然存在的短板。

1. ~~若干已定位的真 Bug~~ —— **已全部修复**。跨会话串文、FTS 写路径失步、
   `search("*")` 崩溃、Prompt Cache 顺序击穿、分段注入边界、`/improve` 三 bug、
   ToolRegistry 超时不生效、`cygpath` 隐性依赖 `PATH`，12-08 清零。
   实施细节见 §三 与 `docs/00-overview/development-history.md` 的 12-08 一节。
2. **结构膨胀与交互延迟**（未动）：
   - `core.py` **2372 行**、`session_store.py` **1615 行**，
     均已超过 `architecture-review.md` 设的 1500 行警戒线
   - 每轮前同步串行调用 `expand_query()`（`core.py:1928`）——
     一次真 LLM 往返，仍在热路径上
   - 全链路非流式输出、禁用并发只读工具
3. **jieba 初始化 1.4s/进程**（本轮实测发现）：
   `import jieba` 0.61s + 首次 `cut()` 建前缀词典 0.79s。
   `chat()` 里 `_inject_memories → search → tokenize` 占 1.63s，其中 0.81s 是它。
   **没动**，理由见 §三「实测修正」。
4. **距离“趁手个人助理”的生态与主动性缺口**：
   仍停留在“单机同步 CLI 脚本”形态，缺流式渲染、缺 MCP/外部服务接入、
   缺定时调度（Cron）与后台长任务主动汇报。

---

## 二、文献调研核实结论（参考外部资料时的避坑提示）

对 `docs/` 内 AI 生成的文献调查做了联网交叉核验，结论是 **绝大部分核心论文、会议与数据真实可靠，但存在“细节误抄”和“不可直接套用”的坑**：

| 来源文档 | 核实项 | 核实结论 | 使用建议 |
|---|---|---|---|
| `docs/07-phase4-proactive/phase4-implementation-report.md`、`interaction_mode.py` | `arXiv:2605.25284` (*Knowing but Not Showing*)、`arXiv:2605.07937` (*Ask Early, Ask Late, Ask Right*, NeurIPS 2026) | **真实存在**，10% goal 窗口 / 50% input 窗口结论与原文实验一致 | 可继续作为交互时机设计的理论依据 |
| `docs/07-phase4-proactive/phase4-step2-memory-injection-design.md` | `MemCredit (arXiv:2611.15600)`、`MMA (AACL 2026 long.85)` | **真实存在**，WebShop `0.612 / 152.1 tokens` vs BM25 `597.0 tokens` 与 `2026.aacl-long.85` 均吻合 | 阈值设计可参考，但本地系数仍需用自有真实样本校准 |
| `docs/90-research/knowledge-graph-memory-survey.md` | `arXiv:2601.01280` / `2026.acl-long.1232` (*Does Memory Need Graphs?*) | **真实存在**，`DescGraph 0.661→0.766`、`SimGraph 0.706→0.604` 指标属实；但同文档对 Zep 检索延迟写了两处不同数值（第 30 行约 300ms、第 87 行 `<200ms`） | “小规模单用户先别上图谱”结论成立，引用次要数据时需回查原文 |
| `docs/90-research/memory-research.md` | `PlugMem (arXiv:2603.03296, ICML 2026)`、`Mem0 (2504.19413)`、`Zep (2501.13956)`、Hermes 三层记忆架构 | **论文与架构真实**；但该文档曾把 Hermes 的 `FTS5 trigram` 当作“中文全文搜索的现成答案” | **典型反例**：纸面调研照搬在中文场景直接 0% 命中，已被 `memory-retrieval-benchmark.md` 实测证伪 |
| `docs/05-cross-platform/agent-concurrency-interrupt-survey.md` | `openai/codex #13976`、`Live-SWE-agent (45.8%)`、`claude-code-from-source.com` | **真实存在** | 注意 `claude-code-from-source.com` 属于社区基于源映射的第三方逆向分析，只能借鉴思路，不能当官方稳定 API |
| `requirements.txt:11-15` | 声称 `openai 3.x` 全系依赖 `httpx2`（特注“包名是 httpx2，不是 httpx”） | ~~事实错误（包名混淆）~~ **→ 勘误：这条判错了，注释是对的。见下方「勘误」** | 保留原注释，不要改 |

### 勘误（2026-12-11）：`httpx2` 不是笔误

上面最后一行原来写「**事实错误（包名混淆）**，实际是 `httpx` 与旧版
`brotli` 的兼容问题」。**这个判断是错的。**

实测：

```
$ pip index versions openai        → 最新 3.66.0
$ openai 3.22.0 的 PyPI 元数据:
    requires_dist → ['httpx2<3,>=2.12.0']     ← 就是 httpx2
$ pip show httpx2
    Name: httpx2   Version: 2.18.0
    Homepage: https://github.com/pydantic/httpx2
    Summary: The next generation HTTP client.
```

`httpx2` 是 **pydantic 组织维护的真实包**（`httpx` 的下一代），
openai 3.x 确实依赖它。而本地装的 openai 1.97.1 依赖的是 `httpx<1,>=0.23.0` ——
**两个版本的依赖不是同一个包**，所以"包名混淆"的说法站不住。

`requirements.txt` 里那段注释（为什么把 openai 上界卡在 `<2`）**是正确的，
应保留原样**。原先"后续排查时修正该注释"的建议作废。

---

## 三、近期工作建议（按 P0 → P1 → P2 推进）

### P0：先修已定位的真 Bug（按数据正确性 → 缓存性能 → 工具可靠性排序）

> **状态（2026-12-09）：全部完成。** 5 项均已落地并推送，全量 1007 passed。
> 实施中有一项结论需要修正 —— 见本节末尾「实测修正」。

目标是**消除跨会话串文与静默索引偏差、恢复自我改进可用性、堵住崩溃与隐性阻塞**。

1. **修复 `session_store.py` 跨会话串文、进程内 FTS 失步与 `search("*")` 崩溃（最高优先级：数据正确性）**
   - **位置**：`session_store.py:1049-1093`、`:955-971`、`:1003-1010`、`:1146-1174`、`:1228-1410`
   - **问题**：
     1. `_restore_snippets()` 按 `sequence` 回查 `messages` 表时漏了 `AND session_id = ?`，中文 FTS 命中历史消息时会取到其他会话同 `sequence` 的内容（跨会话串文）。
     2. `add_memory()`、`delete_memory()`、`add_lesson()`、`delete_lesson()`、`archive_tool_results()` 未同步 FTS 或重置 `_index_checked`，导致同进程内新记忆/新教训搜不到、已删记录仍被召回。
     3. 纯符号或单字查询（如 `search("*")`、`search("?")`、`search("图")`）走入 `_fts_query()` 时未捕获 `sqlite3.OperationalError`，直接崩溃；且 `{2,}` 正则直接丢弃混合查询中的单个中文/英文字符。
   - **改法**：
     1. `message` 源回表查询强制加 `AND session_id = ?`。
     2. 在记忆/教训/归档的写路径中增量同步 `fts_en`/`fts_zh`（或使 `mark_index_dirty()` / `_index_checked` 在进程内生效）。
     3. `_fts_query()` 补齐 `except sqlite3.OperationalError: return []`。
   - **验收**：编写跨会话同 `sequence` 的中文检索单测；验证同进程内 `add_memory` / `delete_memory` / `add_lesson` 后立即 `search()` 结果一致；验证 `search("*")`、`search("?")` 不崩溃。

2. **修复 Prompt Cache 前缀顺序击穿与动态分段注入边界**
   - **位置**：`core.py:774-779`、`:1468-1494`、`:1696-1711`、`:1763-1770`
   - **问题**：
     1. **缓存顺序错误（必定发生）**：每轮随 `user_input` 动态变化的 `_inject_memories(user_input)` 排在静态 `_inject_skills()` 之前，每次命中记忆变化都会击穿后面整段技能索引的 Prompt Cache。
     2. **截断边界隐患（条件触发）**：`_strip_memory_block()`、`_inject_skills()`、`_inject_lessons()` 均用 `content[:idx]` 截断到文末。在“Turn 1 与 Turn 2 都有记忆”时记忆在前不会被删；但一旦遇到“Turn 1 无记忆 → Turn 2 新增记忆”（记忆被追加在 `## 可用技能` 后面），紧接着 `_inject_skills()` 的 `content[:idx]` 会把刚注入的记忆一并抹掉。
   - **改法**：
     1. 将注入顺序调整为“静态在前、动态在后”：`cwd -> workspace -> skills -> memories -> lessons -> datetime`（对应调整 `test_skills.py` 中对位置/顺序的断言，保持 `datetime` 仍在最后）。
     2. 抽出通用的分段替换逻辑 `_inject_section(marker, block)`，按区块起止替换而非截断到文末。
   - **验收**：验证动态记忆变动时 `## 可用技能` 前缀逐字节保持不变；覆盖“Turn 1 无记忆 → Turn 2 新增记忆”的保留测试。

3. **修复 `/improve` 自我改进链条**
   - **位置**：`self_improve.py:139-153`、`:184-197`
   - **问题**：`_generate_new_content()` 读了 `original` 却没有塞进 `prompt`；`verify_change()` 用文件名做 `import <basename>`，修改 `tools/*.py` 时导入门必挂；pytest 命令未传 `--ignore=tests/manual`。
   - **改法**：将 `original` 源码（含合理长度提示）传入 prompt；按相对于 `PROJECT_ROOT` 的包路径计算模块名（`tools.terminal`）；pytest 验证门增加 `--ignore=tests/manual`。
   - **验收**：补充单测校验传给 `llm.chat` 的 prompt 确实包含原文件内容，以及 `verify_change("tools/terminal.py")` 的导入门能通过。

4. **修复 `tools/terminal.py` 的 `cygpath` 对 `PATH` 的隐性依赖**
   - **位置**：`tools/terminal.py:428-437`
   - **问题**：`_find_bash()` 已绕开 `PATH` 用绝对路径定位 git-bash，但 `_msys_to_native()` 第 429 行直接调裸 `"cygpath"`。在未将 git-bash `usr/bin` 加入 `PATH` 的精简环境/沙箱中，`cygpath` 找不到会导致 `/tmp/...` 路径转换失效。
   - **改法**：根据 `_find_bash()` 的位置优先推算同套 git-bash 下的 `cygpath.exe`（如 `.../usr/bin/cygpath.exe`），找不到再回退 `"cygpath"` 和正则兜底。
   - **验收**：移除环境 `PATH` 中的 git-bash 路径后，`tests/test_terminal_features.py` 依然全绿。

5. **修复 `ToolRegistry` 通用超时阻塞与平台硬编码细节**
   - **位置**：`tools/registry.py:203-221`、`prompt.py:195`
   - **改法**：`_run_with_timeout()` 不使用 `with ThreadPoolExecutor(...)` 上下文管理器（避免退出时 `shutdown(wait=True)` 死等卡住的线程），超时时直接 `executor.shutdown(wait=False, cancel_futures=True)` 后抛出 `TimeoutError`；`prompt.py:195` 的 `os_info` 改为按 `sys.platform` 动态描述（不要在 Linux/macOS 下也写死 `Windows via git-bash`）。

#### 实测修正（2026-12-09）

实施 P0-5 时实测了本节开头的性能判断，**主因结论有误**：

| 本文声称 | 实测 |
|---|---|
| 单次 terminal 调用 1.8–2.0s | **1.02s** |
| `cygpath.exe` 是固定开销的一部分 | **0.04s**，可忽略 |

真正的大头在别处。profile `chat()`：

```
chat()                     1.927s
 └─ _inject_memories       1.625s
     └─ search()           1.624s
         └─ tokenize()     1.610s
             └─ _get_jieba 0.809s   ← 导入 jieba
```

`import jieba` 0.61s + 首次 `cut()` 构建前缀词典 0.79s = **每进程约 1.4s**。
实证：不碰 jieba 的 `test_confidence.py` 20 条 0.08s；碰 jieba 的
`test_tokenize_search.py` 14 条 3.42s。

**这不是 terminal 的成本，诊断时把它归因到 git-bash 启动是错的。**
该项未处理（改它要先把 tokenize 做成可注入，会削弱 3 条验证真实分词质量的测试）。

---

### P1：降低等待延迟 & 治理架构膨胀（建议 1～2 周）

> **状态（2026-12-11）：四项全部未动。** 本轮只做了 P0 和测试提速
> （测试提速是 P1 之外的事，见 `development-history.md` 12-09 一节）。

目标是**让日常对话从“卡顿批处理”变成“流畅即时交互”，并把核心模块重新拉回可维护尺寸**。

1. **消除每轮必发的一次同步 LLM 往返（立竿见影降延迟）** ⏳ 未动
   - **位置**：`core.py:1928`（`_retrieve_history_evidence` 调用 `expand_query`）
   - **建议**：当前已切换为 `jieba` 词级分词，直接用原问句即可完成多词 OR 检索。先跑零 LLM 开销的本地 FTS；仅当常规记忆和本地历史 FTS 均无命中（或用户明确在追溯远期上下文）时，才触发 `expand_query()` 兜底。
   - **补充（2026-12-11 实测）**：这条的收益可能比想象中大。
     `chat()` 基线 1.93s，其中 `_inject_memories → search → tokenize` 占 1.63s。
     若把 `expand_query` 去掉，还要再省一次往返。
2. **引入流式输出（Streaming）** ⏳ 未动
   - **位置**：`llm.py`、`ui.py`、`core.py`
   - **建议**：在 `LLMClient` 增加 `stream=True` 支持，边收边输出 `reasoning_content` 与正式回复文本（同时累积 `tool_calls` 增量分片与 `usage`），大幅降低长推理与长回复时的体感卡顿；保持 `SilentRenderer` / 测试模式仍可拿完整结果。
   - **核实**：`llm.py` 里目前无任何 `stream` 相关代码。
3. **对 `core.py` 和 `session_store.py` 做克制的定向拆分** ⏳ 未动
   - **现状（2026-12-11 实测）**：`core.py` **2372 行**（`_inject_*` 相关还有 34 处引用）、
     `session_store.py` **1615 行**。`injections.py` / `interrupt.py` 均未创建。
     不宜再继续往里堆新功能（尤其是即将接入 Cron / Gateway / MCP）。
   - **建议切分方案**（保持单向依赖、不伤及现有测试入口）：
     - 从 `core.py` 拆出 `injections.py`（system 各段注入与缓存排序）和 `interrupt.py`（`_InterruptListener` + `/p` 检查点收集）；将 `/improve` 的完整闭环编排迁回 `self_improve.py`。
     - `SessionStore` 抽统一连接上下文辅助函数（确保所有方法均有 `try/finally` 关闭连接并设置 `busy_timeout`），并评估按表拆分 Repository/Mixin。
4. **激活 `retention.py` 并清理本地体积膨胀** ⏳ 未动
   - `retention.py` 已写好但无生产调用入口（`main.py` / `core.py` 里 grep 无引用）：
     建议在 `main.py` 加入 `/archive`（先 preview `plan()`，确认后执行 `apply=True`）。
   - **`garage/` 现为 1.4 GB**（原文写 1.31 GB），大头是三个旧库备份：

     | 文件 | 体积 |
     |---|---|
     | `session.db.bak_before_img_export` | 597 MB |
     | `session.db.bak_20261118_165605` | 375 MB |
     | `session.db.corrupted_20261201` | 342 MB |

     其中 `corrupted_20261201` 是 12-01 图片撑爆那次事故的残留，确认无用后可删。
   - 顺手对齐小处文档漂移 —— **本轮已处理**：
     `docs/README.md` 的计数与时间跨度、`roadmap.md` 的 11 个失效链接、
     `fts-search.md` 的 trigram 过时描述、`requirements.txt` 的 `httpx2` 注释
     （经核实**是正确的，不需要改**，见 §二 勘误）。
   - **另一处待核实的文档漂移**：`docs/04-hardening/interrupt-semantics-plan.md`
     仍标着「状态：**待评审**（未动手改代码）」，但 `core.py:1007-1060`
     已经能看到相关的占位/补全逻辑，且 `core.py:1852` 有 `status: "interrupted"`。
     **这个方案的完整落地程度本次没有核实清楚**（四状态枚举 `executed /
     interrupted / skipped / unknown` 在代码里没有对应定义）——
     下次动这块前应先确认，不要直接采信文档里的"待评审"。

---

### P2：补齐“趁手个人助理”的核心能力（按高频场景渐进落地）

> **状态（2026-12-11）：全部未动。**
> 核实：`prompt.py` / `tools/registry.py` 里没有 `isParallelSafe` 之类的并发分区；
> 全库无 MCP 相关代码；`input_source.py:78` 有 `QueueSource` 类但未与
> `ui.run_in_terminal` 合流；无 Cron 模块。

建议结合你自己的日常使用高频场景（如教案/课件处理、文献整理、日常提醒、多设备触发），按以下顺序推进，避免重演大而无用的抽象。

1. **只读工具并发安全执行**
   - 参考 `docs/05-cross-platform/agent-concurrency-interrupt-survey.md` 的 `isParallelSafe` 分区思路，放开 `prompt.py` 中“一次只能调一个工具”的硬限制：当批次内仅包含只读工具（`read_file`、`read_image`、`web_search`、`web_extract`）时允许并发执行；涉及 `write_file` 或 `terminal` 默认保守串行。这能明显减少多文件检索和网页调研时的轮次消耗。
2. **接入轻量 MCP Client（或统一外部工具桥）**
   - 目前仅靠 `terminal` + 读写/搜索无法方便对接个人生态。与其把日历、邮件、笔记、待办逐个硬编码成工具，不如引入标准 MCP Client 作为通用扩展口，同时把 `tools/` 与个人数据接入解耦。
3. **打通 `QueueSource` + 最小可用后台任务/定时提醒（Cron）**
   - 完成 `input_source.py` 中 `QueueSource` 与 `ui.py` `run_in_terminal` 的最后几步合流，让 agent 跑在后台线程、主线程随时可打断或排队输入。
   - 在此基础上做一版极简 **Cron + 主动汇报**（例如本地定时任务表 + 桌面/邮件/Webhook 推送通道），把项目从“被动问答脚本”真正变成“能主动替你盯事的个人助理”。
4. **记忆与技能的生命周期整理**
   - 为 `/memories` 增加过期清理、合并超长旧条目（`phase4-step2-memory-injection-design.md` §8.5 提到的 5 条 355 字存量记录拆分）和按类别浏览命令，防止随着日常使用几个月后记忆质量退化。

---

## 四、本轮实际做了什么（2026-12-08 ~ 12-11）

| 时间 | 内容 | 对应本文件 |
|---|---|---|
| 12-08 | **P0 五项全部修复并合并** | §三 P0 |
| 12-09 | **测试提速** 165s → 52s（-n 8） | 本文件未提（方向不同） |
| 12-09~11 | **文档漂移修复** 7 处 | §三 P1-4 的一部分 |
| — | P1 四项、P2 四项 | **全部未动** |

### 测试提速（本文件没写，但值得记）

本文件的性能分析只关注“为什么单条测试慢”，没考虑**并行**。
实测四步：

| 步骤 | 做法 | 效果 |
|---|---|---|
| 1 | 非终端测试换 fake tool（`conftest.fast_tools`） | 93.5s → 30.4s |
| 2 | `cwd` 记录文件按进程隔离（带 pid） | 顺带修多实例串扰 |
| 3 | 超时测试：`timeout=3→1`、固定 sleep 改轮询、参数校验打桩 | 41.6s → 33.6s |
| 4 | 计时类测试打 `timing` 标记，与 xdist 并行兼容 | -n 8 连跑三次稳定 |

**方案 4 有个本文件没预见的坑**：计时类测试（断言"N 秒内必须返回"）
与并行不兼容 —— 多 worker 抢 CPU 会让断言假失败。
实测 `-n 8` 连跑 3 次：1003 passed / 1 failed / 2 failed。
必须先打 `timing` 标记隔离，否则"测试随机红"比慢更糟。

### 文档漂移修复清单

| 文档 | 问题 |
|---|---|
| `fts-search.md` | 整份还在描述 trigram 方案（代码已改 jieba） |
| `roadmap.md` | 11 个相对链接失效（`./xxx.md` 应为 `../xx/xxx.md`） |
| `roadmap.md` | Phase 3/4 已完成却挂在「规划中」下 |
| `docs/README.md` | 3 处文档计数错误、2 处时间跨度过时 |
| `cross-session-memory.md` | `fts_zh(trigram)` 未更新 |
| `architecture-review.md` | 行数快照停在 2026-08-21 |
| `development-history.md` | 阶段 6 时间跨度 + 缺 12-08/09 记录 |

`requirements.txt` 的 `httpx2` 注释**经核实是正确的，未改**（见 §二 勘误）。

