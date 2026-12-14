## 已完成

### Phase 0 — 最小原型

核心 Tool-Calling Loop 跑通，奠定所有后续阶段的基础。

| 组件 | 说明 |
|------|------|
| `core.py` | DummyAgent 核心循环：调 LLM → 执行工具 → 回注 → 再调 |
| `llm.py` | LLM API 封装（OpenAI 兼容协议，当前使用 DeepSeek） |
| `tools/registry.py` | Tool + ToolRegistry 注册表模式 |
| `tools/terminal.py` | terminal 工具（`subprocess.run`, `shell=True`） |
| `prompt.py` | System Prompt 构建器，动态从注册表获取工具列表 |
| `main.py` | CLI REPL 入口 |

设计文档：`docs/00-overview/design.html`（英文）、`docs/00-overview/design-zh.html`（中文）

### Phase 1 — 工具扩展（已基本完成）

| 工具 | 状态 | 说明 |
|------|------|------|
| `tools/read_file.py` | ✅ 完成 | 支持 offset/limit 翻页；**GBK/BOM 自动识别 + 乱码定位**；**直接读 .docx / .pdf**（按文档结构输出，不截断）—— 2026-12-01 |
| `tools/write_file.py` | ✅ 完成 | 覆盖/追加/行替换模式、原子写入、Diff 预览、路径安全确认；**`plan=True` 写计划专用模式** |
| `tools/edit_file.py` | ✅ 完成 | 按**内容**定位替换（`old_string` → `new_string`，须唯一匹配）：改已有文件的局部，从源头减重（2026-12-15） |
| `tools/read_image.py` | ✅ 完成 | 读图供多模态分析；**图片存盘不进历史**（base64 落 `garage/_img/`，落库只存路径）—— 2026-12-01 |
| `tools/search_files.py` | ❌ **决定不做** | 搜索文件内容和文件名 —— **terminal 工具已完全覆盖**（`rg` 搜内容、`find` 搜文件名），另做工具属功能重叠（2026-10-16 作者决策） |
| `tools/web_search.py` | ✅ 完成 | 使用 Tavily Search API 返回结构化网络搜索结果 |
| `tools/web_extract.py` | ✅ 完成 | 提取网页正文文本，自动补协议、清洗噪音 |

**当前共 7 个工具**（不含 `read_image` 时为 6 个）。

**dispatch 层加固（已完成/部分完成）：**

- 统一超时控制 ✅
- result 规范化（None → ""、异常兜底） ✅
- 工具执行前的安全过滤（工具级已实现） ✅
  - `terminal`：执行前询问确认
  - `write_file`：目录外路径需用户确认
  - centralized dispatch 级安全过滤还未完全抽象化

---

### Phase 2 — 持久化与记忆（已完成 ✅）

目标：Agent 退出后能恢复对话、跨会话记住事实。四个子阶段 + 综合测试集全部落地：

| 子阶段 | 状态 | 说明 |
|--------|------|------|
| 2.1 环境配置 | ✅ | `DUMMY_API` / `DUMMY_AGENT_BASE_URL` / `.env` 自动加载 |
| 2.2 Context 压缩 | ✅ | 两级压缩（ToolResult 折叠 + 增量摘要）、质量门 8/8、真实冒烟 5/5 — [context-compression.md](../02-phase2-memory/context-compression.md) |
| 2.3 Session 持久化与全文搜索 | ✅ | SQLite 持久化、`/resume` `/sessions`、FTS5 双表（英文词干 + **中文 jieba 分词**，2026-12-07 由 trigram 改来）`/search` — [fts-search.md](../02-phase2-memory/fts-search.md) |
| 2.4 跨 Session 记忆 | ✅ | 方案 4 定稿：全量常驻注入 + 历史 FTS 兜底，T5 28/30 = 93% — [memory-system.md](../02-phase2-memory/memory-system.md) |
| 综合测试集 | ✅ | T1-T4 pytest 72 项全绿 + T5 LongMemEval 真实模型 30 题 93% — [phase2-test-suite.md](../02-phase2-memory/phase2-test-suite.md) |

> 关键决策沉淀：两级压缩 L1/L2 分工与有损边界、FTS 双表方案、记忆方案 4（四轮实验 63%→93%，见 memory-system.md）、工具确认与 /p 打断（docs/experiences/tool-interrupt-star.md）

### Phase 3 — 自主学习（已完成 ✅）

目标：Agent 越用越聪明，不重复犯错。技能沉淀 + 错误学习 + 自我改进，分级实施：

| 子步骤 | 状态 | 说明 |
|--------|------|------|
| 研究定稿 | ✅ | 方法论（工程实践 > SOTA）、三能力域、安全协议（§3.4）、量化评估（§3.5）、workspace 机制、三库边界 — [phase3-research.md](../03-phase3-learning/phase3-research.md) |
| Step 1 技能机制 | ✅ | SKILL.md（原子+工作流）、system 索引注入、/skills 命令 — 真机验证（综述链路完整）[phase3-step1-verification.md](../03-phase3-learning/phase3-step1-verification.md) |
| Step 2 技能创建 | ✅ | create-skill 元技能自举、validate_skill 校验 — 真机验证（创建闭环）[phase3-step2-verification.md](../03-phase3-learning/phase3-step2-verification.md) |
| Step 3 错误学习 | ✅ | lessons 独立库、纠正/工具错误即时反思、按需注入 ≤5、/lessons（三库边界 §8） |
| Step 4 自我改进 | ✅ | /improve 闭环（检测→提案→批准→修改→验证→回退）、安全五道防线、改进记录 — [phase3-step4-manual-test.md](../03-phase3-learning/phase3-step4-manual-test.md) |
| Step 5 Curator | ✅ | 教训**适用条件**(applies_when:模型生成,注入时展示供模型判断) + **退役机制**(`/lessons retire\|restore`,默认不注入) + 计数判据修正(只记检索命中,不含保底填充) —— 2026-10-16 |

> 关键决策沉淀：工程实践 > SOTA 论文（PlugMem 15/30 vs Hermes 93% 实证）、
> 技能原子化+工作流编排（D5=B）、教训独立库+按需检索（可回退）、
> 自我改进"可回退>防错"安全协议、测试方法论文档（tests/methodology/）

### Phase 4 — 自主运行（Step 1~2 已完成 ✅）

目标：Agent 不再被动等待输入，能主动干活、多平台接入。

| 子步骤 | 状态 | 说明 |
|--------|------|------|
| **Step 1 计划与判据** | ✅ **已完成** | 开工前写 `garage/_plan_<sid8>.md`（目标/读到的/推断/步骤，每步带判据）；收尾把计划摆回模型眼前。`write_file(plan=True)` / `read_file(plan=True)` 专用模式，路径与文件名由工具决定 — [phase4-step1-plan-criteria-design.md](../07-phase4-proactive/phase4-step1-plan-criteria-design.md)、[实现报告](../07-phase4-proactive/phase4-implementation-report.md) |
| **Step 1b 推断检查点** | ✅ **已完成** | 计划里出现「推断」时，在第一个工具间隙摆到用户眼前。A 模式（标注不阻塞）/ B 模式（标注并等待）可运行时切换：`--mode=b`、`/mode a\|b`、GUI `subscribe()` |
| **Step 2 记忆注入** | ✅ **已完成** | 检索层：中文 jieba 分词（命中率 0%→100%）。注入层：三道闸门（绝对质量/相关性/置信度＋近似重复）+ 预算作上限，confidence 改结构算分（来源/命中/时效，模型自评只当弱先验）。实测 7/7 判定正确，无关提问注入 0 条 — [设计文档](../07-phase4-proactive/phase4-step2-memory-injection-design.md) |
| 兜底提醒 | ⏸ 讨论未实现 | "该写没写计划"的事后提醒 |
| Cron 调度 | 待做 | 定时任务，如"每天早上 9 点检查服务器状态" |
| Gateway | 待做 | 接入 Telegram / Discord / 邮件等多消息平台 |
| Sub-agent 委派 | 待做 | 复杂任务拆解为子任务并行执行 |
| Plugin 系统 | 待做 | 第三方工具以插件形式注册，不修改核心代码 |

## 规划中

### Phase 4a — 个人助理化（2026-08-14 新目标）

> 项目重新定位：从"从零学习的 Agent 项目"转向**专属个人助理**——真正帮用户干活、
> 让用户愿意持续使用。学习价值保留（设计沉淀已文档化）。
>
> 设计原则：**为真实使用设计**（每个功能服务用户真实场景，不做无场景功能）/
> **越用越好**（记忆 + 技能双沉淀）/ **低摩擦**（启动快、交互短、常用路径一步到位）/
> **可信**（确认 / 打断 / 可追溯，保持）/ **主动**（定时、提醒、监听、汇报）。
>
> 场景驱动开发：作者列真实使用场景 → 评估（复用度 / 工程量 / 频次）→ 加工具或流程。

| 功能 | 说明 |
|------|------|
| Cron 定时提醒 | 定时任务细化：每天检查、每周五生成周报、到期提醒 |
| 文件 / 事件监听 | 监听指定文件、目录、Git 事件变化，触发相应处理 |
| 主动汇报 | 后台任务完成 / 异常时主动通知（不再等用户来问） |
| 后台长任务 | 大任务（批量处理、长调研）后台运行，完成汇报结果 |
| 桌面快捷入口 | 轻量桌面入口（快捷启动 / 系统托盘），不打开终端也能用 |
| 消息平台优先接入 | Gateway 提前到助理化阶段：手机、桌面随时叫它干活 |
| Skills 优先真实场景 | 技能沉淀优先面向高频场景（文献综述 / 周报 / 代码审查流程固化） |

### Phase 5+ — 远期方向

| 方向 | 说明 |
|------|------|
| 树形历史 | 分支对话（而非线性覆盖），每个分支绑定 git worktree |
| 多模态 | Agent 能看图、生成图、语音交互 |
| MCP 协议 | 接入标准工具协议，兼容 MCP 生态的工具 |
| 桌面端 UI | Electron / Tauri 图形界面 |
| Agent 自省 | Agent 分析自身行为日志，发现效率瓶颈并改进 |

---

## 架构原则

| 原则 | 说明 |
|------|------|
| **松耦合** | 核心循环（core.py）不依赖具体工具，通过注册表注册发现 |
| **渐进增强** | 每个 Phase 产出可用产品，不是空中楼阁 |
| **先教后交** | LLM 决定"做什么"，代码决定"怎么做" |
| **路径安全** | write_file 等工具在项目目录内无限制，目录外需用户确认 |
