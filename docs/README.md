# dummy 文档导航

> 本目录按**开发阶段**分文件夹，顺序即时间先后。
> 想知道"我们怎么一步步走到现在"，先读 **[开发演进史](./00-overview/development-history.md)**。

> **术语约定（2026-12-03）**
> - **作者** = 本项目作者本人。文档里凡"作者提出 / 作者决策 / 作者判断 / 作者原话"，
>   都指作者本人的决定和原话。
> - **用户** = dummy 的运行时使用者（运行时角色）。如"等用户确认""用户输入""用户打断"，
>   指 dummy 在跑的时候跟人交互的那一方。
> - **例外**：引用第三方材料（论文、别人的 issue）时，"作者"指那篇论文/该 issue 的作者，
>   在上下文里会写明出处（如 `90-research/` 里"作者原话"指论文作者）。
> - **不改**：代码字面量与功能名（`[用户打断,工具未执行]`、记忆标签「用户明说」/`user_said`）——
>   这些要和代码保持一致。

---

## 按时间（文件夹顺序）

| 文件夹 | 阶段 | 时间 | 主题 | 文档数 |
|---|---|---|---|---|
| [`00-overview/`](#00-overview) | 总览 | — | 设计总文档、路线图、演进史、SRS / MG / MIS | 9 |
| [`02-phase2-memory/`](#02-phase2-memory) | Phase 2 | 07-28 ~ 08-13 | 会话持久化 / Context 压缩 / FTS 搜索 / 跨 session 记忆 | 7 |
| [`03-phase3-learning/`](#03-phase3-learning) | Phase 3 | 08-13 ~ 08-25 | 技能系统 / 错误学习 / 自我改进闭环 | 4 |
| [`04-hardening/`](#04-hardening) | **架构反转期** ★ | 09-03 ~ 09-16 | 判断权还给模型、历史层选型、冲突审计 | 5 |
| [`05-cross-platform/`](#05-cross-platform) | 跨平台期 | 09-17 ~ 12-09 | 输出层 / 环境探测 / terminal 超时 / 工具层超时 / 并发打断调研 | 8 |
| [`06-multimodal/`](#06-multimodal) | 多模态期 | 11-02 | 读图 / 截图设计调研 | 1 |
| [`07-phase4-proactive/`](#07-phase4-proactive) | **事实供给期** ★ | 11-25 ~ 12-09 | 计划与判据 / 推断检查点 / 交互模式 / 记忆注入设计与实现 / UX 与摘要设计 | 4 |
| [`90-research/`](#90-research) | 调研 | 跨阶段 | 记忆系统调研、记忆检索实验、**标识符子词实验**、知识图谱调研、工具结果调研、System 1 评测、输出截断调研 | 12 |
| [`91-experiences/`](#91-experiences) | 复盘 | 跨阶段 | STAR 复盘、测试盲区诊断、验证记录 | 4 |
| [`99-scratch/`](#99-scratch) | 草稿 | 跨阶段 | ★ NEXT-STEPS（待办入口）、体检/评估/排期依据、讨论记录 | 11 |

**注**：没有 `01-phase0-1/` —— Phase 0/1 的文档极少（原型期的设计文档已归入 `00-overview/design-phase0*.html`）。

---

## 按主题

| 想找什么 | 去哪 |
|---|---|
| **总体设计**（判断的归属、四层架构） | `00-overview/design.html`（中文 `design-zh.html`） |
| **路线图 / 后续计划** | `00-overview/roadmap.md` |
| **开发脉络**（为什么这么走） | `00-overview/development-history.md` |
| **系统需求规格（SRS）** | `00-overview/system-requirements.md` |
| **模块指南（MG）**（36 模块分层与职责） | `00-overview/module-guide.md` |
| **模块接口规格（MIS）**（签名/Schema/契约） | `00-overview/module-interface-specification.md` |
| 上下文压缩怎么做 | `02-phase2-memory/context-compression.md` + `phase2.2_plan.md` |
| 记忆系统 | `02-phase2-memory/memory-system.md`、`cross-session-memory.md` |
| 搜索（FTS5） | `02-phase2-memory/fts-search.md` |
| 技能系统 / 教训 / 自我改进 | `03-phase3-learning/phase3-research.md` |
| **为什么删掉验证门、护栏为什么退成观察者** | `04-hardening/` + `91-experiences/verification-gate-rollback-star.md` ★ |
| 历史层为什么选"单点收口" | `04-hardening/arch-history-experiment.md` |
| terminal 超时/卡死 | `05-cross-platform/terminal-timeout-fix-plan.md`（技术）+ `terminal-timeout-explained-simply.md`（通俗） |
| **工具层超时（两种超时别搞混）** | `05-cross-platform/tool-layer-timeouts.md` —— terminal 的 Popen 超时 vs ToolRegistry 的线程池超时 |
| **残留进程报告**（含已排除方案的实测） | `05-cross-platform/lingering-process-report.md` |
| **输入层换 prompt_toolkit（方案）** | `05-cross-platform/prompt-toolkit-migration-plan.md` |
| **临时产物登记与清理（设计占位）** | `05-cross-platform/temp-artifact-registry-design.md` |
| 工具并发 / 打断各家怎么做 | `05-cross-platform/agent-concurrency-interrupt-survey.md` |
| **读图 / 截图（设计调研）** | `06-multimodal/vision-and-screenshot-design.md` |
| 打断语义改进（**已实施**） | `04-hardening/interrupt-semantics-plan.md` |
| **Phase 4 计划机制怎么做的** ★ | `07-phase4-proactive/phase4-implementation-report.md`（实现报告） |
| **面向 dummy 用户的新功能说明** | 仓库根目录 `WHATS-NEW-DEC3.md` |
| **测试盲区诊断为什么没抓住真 bug** ★ | `91-experiences/test-blind-spots.md` |
| **输出截断与 `edit_file` 方案调研** | `90-research/output-truncation-survey.md` |
| **当前唯一待办入口** ★ | `99-scratch/NEXT-STEPS.md` |
| 记忆系统外部调研 | `90-research/memory-research.md`、`agent-memory-report.html` |
| 工具结果该怎么结构化 | `90-research/tool-result-*.md`、`research-structured-tool-results.md` |

---

## 各文件夹说明

### 00-overview
**看什么**：项目的"是什么"和"往哪去"。

- `development-history.md` —— **演进史**（推荐先读这个）
- `design.html` / `design-zh.html` —— 总设计文档（中英双版，含 §2「判断的归属」）
- `roadmap.md` —— 路线图（Phase 划分与决策点）
- `system-requirements.md` —— **系统需求规格（SRS）**：FR-1~FR-7、NFR-1~NFR-5 与外部边界
- `module-guide.md` —— **模块指南（MG）**：按信息隐藏原则划分 M1–M6 六层（全量 36 模块）与可追溯矩阵
- `module-interface-specification.md` —— **模块接口规格（MIS）**：导出签名、数据结构、SQLite Schema 与契约细节
- `design-phase0.html` / `design-phase0-zh.html` —— 最初的原型设计（已归档）

### 02-phase2-memory
**看什么**：怎么让对话"记得住、装得下、找得回"。

- `phase2.2_plan.md` —— 压缩的实施计划（**本项目第一份"先写计划再实施"的文档**）
- `context-compression.md` —— 压缩机制说明
- `phase2-test-suite.md` —— Phase 2 测试集
- `memory-system.md` / `cross-session-memory.md` —— 记忆系统（含方案对照 19/30 → 28/30）
- `memory-persistence.md` —— 持久化
- `fts-search.md` —— FTS5 全文搜索

### 03-phase3-learning
**看什么**：怎么让它"越用越好"。

- `phase3-research.md` —— 完整研究文档（技能/教训/自我改进 + 决策点 D3/D4/D5）
- `phase3-step1-verification.md` —— 技能机制验证报告
- `phase3-step2-verification.md` —— 技能创建验证报告
- `phase3-step4-manual-test.md` —— 自我改进手动测试指南

### 04-hardening ★
**看什么**：**全项目最重要的转折** —— 代码从"替模型判断"退回"只提供事实"。

- `p1b-verification-design.md` —— 验证门的原始设计（**注意：结论已被推翻**，见演进史阶段 4）
- `arch-history-experiment.md` —— 历史层四路并行对照的实验结论
- `cross-component-audit.md` —— 跨组件冲突审计（修掉 4 处互相矛盾的设计）
- `hermes-vs-dummy-tool-loop.md` —— 与 Hermes 的循环机制对照
- `interrupt-semantics-plan.md` —— 打断语义改进方案（**正文四步已实施**，§8 的阶段二/三仍是待办）

### 05-cross-platform
**看什么**：跨平台适配 + 输出层 + 实测发现的实现缺陷。

- `terminal-timeout-fix-plan.md` —— terminal 超时失效的诊断与修复（**含 10 个实测实验**）
- `terminal-timeout-explained-simply.md` —— 同上的通俗版（工人/水管/小工）
- `agent-concurrency-interrupt-survey.md` —— 8 个系统的并发/打断机制横向调研

### 06-multimodal
**看什么**：让模型"看"图片的能力（读图 / 截屏）。

- `vision-and-screenshot-design.md` —— **设计调研**：多模态实测、四家同类工具的做法对比（Hermes / Claude Code / OpenCode / DeepSeek Harness）、dummy 的改造方案与待决问题

### 07-phase4-proactive ★
**看什么**：**事实供给期（Phase 4）**「计划机制」的完整落地——从设计到实现、从问题到验证。
> 阶段名在 development-history 里叫「**事实供给期**」：从「给规则」到「给事实」。

- `phase4-step1-plan-criteria-design.md` —— 设计草案 v0.2：开工前写计划与判据、收尾回显
- `phase4-step2-memory-injection-design.md` —— **记忆注入的选择策略（已实现）**：confidence 五种算分方案对比（结论：模型自评不可校准，改结构规则）、400 字符预算改阈值驱动（三道闸门 + 预算作上限）。§8 记录了实现中踩出的三个设计缺陷。引 MemCredit / Mem0 / AACL 2026 一手材料
- `phase4-implementation-report.md` —— **阶段技术报告（11-18 ~ 12-03）**：15 个提交、5531 行改动背后的完整脉络。三起真实事故的诊断、五项机制的落地、三个真 bug 的修复，以及"反馈里有没有缺口"这个分档的由来

### 90-research
**看什么**：外部调研（不是 dummy 自己的设计，而是"别人怎么做的"）。

- `memory-research.md` —— Agent 记忆系统调研（多层架构 + 论文）
- `memory-retrieval-benchmark.md` —— **记忆检索方案对比实验（2026-12-07）**：四方案实测（trigram / 滑窗 / jieba / 向量），LoCoMo 698 条中文查询 + dummy 真实 34 条记忆。结论：中文检索失效的根因是 trigram 的 2 字词盲区，jieba 分词修好后命中率 0% → 100%
- `identifier-subword-benchmark.md` —— **英文标识符子词检索方案对比实验（2026-12-14）**：porter 切不开驼峰（`HiberbootEnabled` 一个 token）。四方案实测（split_camel / split_all / **dual** / trigram）× 两个语料（Python 标准库 13 万行 + 真实记忆 37 条）。结论：选 dual，子词 R@5 0.373 → 0.700
- `agent-memory-report.html` —— 深度报告网页版（15 项工作逐一拆解）
- `knowledge-graph-memory-survey.md` —— 知识图谱式记忆系统调研（Zep/Cognee/Mem0/Letta + ACL 2026 受控实验）
- `knowledge-graph.html` —— 知识图谱
- `tool-result-success-failure-survey.md` —— 工具结果"成功/失败"判定调研
- `tool-result-structuring-design.md` —— 结构化设计
- `research-structured-tool-results.md` —— 结构化工具结果调研
- `output-truncation-survey.md` —— **模型输出截断（`max_tokens`）防护与恢复机制调研（2026-12-14）**
- `agent-memory-report.mobile.html` —— 移动版（**未跟踪文件**）

### 91-experiences
**看什么**：复盘 —— 做对了什么、做错了什么。

- `verification-gate-rollback-star.md` —— ★ **验证门/护栏被推翻的完整 STAR 复盘**（六条教训）
- `test-blind-spots.md` —— ★ **1111 条测试为什么没抓住关键 bug**（测试盲区诊断 + 六条用例设计启发）
- `tool-interrupt-star.md` —— 工具打断功能开发复盘
- `verification-log.md` —— 关键验证记录

### 99-scratch
**看什么**：过程中的讨论与评估草稿（未成定论）。

- **`NEXT-STEPS.md`** —— ★ **「下一步做什么」的唯一入口**（12-14 整理）。要看待办就看这份
- `next-steps-2026-12-08.md` · `quality-review-2026-12-12.md` · `pending-designs-2026-12-12.md`
  · `work-plan-2026-12-13.md` · `product-direction-v2-2026-12-13.md` · `architecture-review.md`
  —— 这些已标注「**不是待办入口**」，保留作**依据**（体检结论 / 方案正文 / 排期理由）
- `discussion-notes.md` —— 待讨论事项
- `intent-recognition-eval.md` / `web-search-rework-eval.md` —— 评估记录
- `现状说明.md` —— 白话版现状（只给作者自己看，不对外）

---

## 关于路径变更（2026-10-14）

**本目录的文件曾全部平铺在 `docs/` 根下**，2026-10-14 按开发阶段重新归类到子文件夹。

- `git` 历史保留完整（用 `git mv`，可 `git log --follow <file>` 追溯）
- 仓库 README / README_CN / WHATS-NEW 里的路径引用已同步更新
- **如果看到旧路径**（如 `docs/phase3-research.md`），对应新位置是 `docs/03-phase3-learning/phase3-research.md`

---

## 关于 `skills-drafts/`

**未跟踪的草稿目录**（不进 git），存技能相关的临时草稿。与主文档体系无关。

---

## 文档之间的引用关系

```
development-history.md (演进史)
    │  串起所有阶段
    ├─→ 00-overview/design.html         (当前架构的权威描述)
    ├─→ 04-hardening/                   (转折期的原始材料)
    │      └─→ 91-experiences/verification-gate-rollback-star.md  (为什么推翻)
    ├─→ 05-cross-platform/              (跨平台期的实测记录)
    ├─→ 06-multimodal/                  (多模态期：读图/截屏)
    ├─→ 07-phase4-proactive/            (事实供给期：计划与记忆注入)
    ├─→ 90-research/                    (跨阶段调研与实证实验)
    ├─→ 91-experiences/                 (STAR 复盘 / 测试盲区诊断)
    └─→ 99-scratch/NEXT-STEPS.md        (当前唯一待办入口)

roadmap.md (路线图)
    │  记录 Phase 划分 + 已定/待定决策
    └─→ 各阶段的 research / plan 文档
```

**维护约定**：新增文档放进**对应阶段的文件夹**；如果是跨阶段的外部调研，放 `90-research/`；过程性草稿放 `99-scratch/`。
