# 架构评估 — 耦合/内聚审查(2026-08-21)

> **⚠️ 本文已不是待办入口（2026-12-14 整理）。**
> 要看「接下来做什么」→ 去 [`NEXT-STEPS.md`](./NEXT-STEPS.md)。
> 本文保留作**架构预警线的出处** + 3 项定向重构的决策记录（2 项已做，1 项对应 NEXT-STEPS §1.1）。
> 背景:Phase 0 → 现在,功能不断叠加(记忆/压缩/FTS/技能/教训/自我改进),
> 用户担心耦合太强内聚太低,问是否需要整体重构。
> 结论:**不需要整体重构,值得 3 项低成本定向重构**。本文档记录证据与决策。

---

## 1. 现状数据(2026-08-21 实测)

> **2026-12-09 更新**：下表是当时的快照，保留作对照。两个核心模块已显著增长：
>
> | 模块 | 2026-08-21 | 2026-12-09 | 增幅 |
> |---|---|---|---|
> | `core.py` | 1225 行 | **2387 行** | +95% |
> | `session_store.py` | 804 行 | **1615 行** | +101% |
>
> 两者都已**超过本文 §4 设的 1500 行预警线**。拆分方案见 §4，尚未实施。

| 模块 | 行数 | 职责 |
|------|------|------|
| core.py | 1225(34 方法) | 编排:对话循环/注入×5/学习/自我改进/会话/打断/用量 |
| session_store.py | 804(27 方法) | 持久化:sessions/messages/archives/memories/lessons/FTS/usage |
| main.py | 494 | CLI:命令分发/交互循环 |
| tools/(registry + 6 handler) | ~1060 | 工具层 |
| compressor.py | 421 | 上下文压缩(L1+L2) |
| llm.py | 332 | OpenAI 兼容 API 层 |
| self_improve.py / memory.py / skills_manager.py / lessons.py | 235/194/171/120 | Phase 2/3 功能模块 |
| prompt.py / colors.py | 134/53 | 提示词/配色 |
| **总计** | **~5357** | |

依赖方向:main → core → {llm/compressor/session_store/memory/lessons/
skills_manager/self_improve/colors/prompt};功能模块间几乎零互依赖。
**无循环依赖**(全部模块可独立导入,实测 OK)。

## 2. 评估结论

### 健康面(骨架对)
1. 分层清晰:API 层 → 存储层 → 功能模块 → 编排层(core)→ CLI
2. 依赖方向单向(core 编排,功能模块不反向依赖)
3. 每功能模块独立可测(115 项测试按模块分文件)
4. Phase 2/3 新功能(memory/lessons/skills/self_improve)都做成了独立
   新文件,没有塞进 core——模块化纪律有效

### 问题面(2 个胖文件 + 重复)
1. **core.py 1225 行混 7 类职责**:对话循环/注入族/学习族/自我改进
   编排/会话管理/打断机制/用量统计——"牵一发而动全身"风险最高的文件
2. **session_store.py 804 行/27 方法**:单类承载 6 类数据表 + FTS 双表
3. **5 个 _inject_* 方法同构**(找 marker → 替换/追加 → 写回):DRY 重复
4. main.py 命令 if 链(可表驱动);run_improvement 局部 import shutil

## 3. 决策:不整体重构,做 3 项定向重构

**不整体重构理由**:
- 骨架对(分层 + 单向依赖 + 无循环 + 模块可测),重构收益来自修坏结构
- 115 项测试是安全网,整体重写撕掉网,风险 > 收益
  (与"可回退 > 防错""现有内容不动只追加"哲学一致)
- 先例:架构 pivot 用新建项目,不重写

**3 项定向重构**(合计 1-2 小时,Phase 3 收尾后做):
| # | 改动 | 消重复 | 估时 | 状态 |
|---|------|------|--------|--------|
| 1 | core 注入族抽 `_inject_section(marker, block)` | 消重复 ~50 行 | 0.5-1h | ✅ 已做（2026-12-08，`core.py:1470` 附近） |
| 2 | main 命令 if 链 → 分发表 | 加命令改一行 | 0.5h | ❌ **评估后不做**，理由见下 |
| 3 | run_improvement 局部 import 提顶部 | 风格统一 | 5min | ✅ 已做（2026-12-13） |

> ### 第 2 项：评估后不做（2026-12-13）
>
> **结论：不做分发表。改为补分派契约测试。**
>
> **原估时 0.5h 是错的**，实测 2–3h。多出来的部分不是体力活，是三个特殊形状：
>
> | 形状 | 为什么不能简单进 dict |
> |---|---|
> | `/resume` vs `/resume <id>` | 两条独立分支，顺序不能颠倒 |
> | `/mode` | `== or startswith` 混合条件，得单独特例 |
> | `/sessions vs /sessions del` | 前缀会吞掉子命令，del 靠分支内二次判断 |
>
> 涨价的一半还得花在**先补测试**上——分派链此前零测试。
>
> **不做的三条依据**：
>
> 1. **收益本身很小**。分发表省的是"加命令时少改一处"，但从提交记录看命令大约
>    一两个月加一条（`/mode` 12-01、`/workspace` 11-02、`/improve` phase3），
>    而且加了还得同步改 `print_help()` —— 表省不掉这一步。为这个频率付 2–3 小时
>    不划算。
> 2. **风险落点不好**。分派链零测试（`test_main_bootstrap.py` 只锁 `load_dotenv`
>    顺序和 traceback；`handle_*` 那四个纯函数另有测试，但"哪条输入走哪个分支"
>    没人测）。而且链里有两条分支**动数据**：`/sessions del` 会删会话、删当前会话
>    还会 `agent.reset()`；`/history del` 会改历史并 `_persist_history()`。
>    分派写错不会报错，**只会静默走错分支** —— 这类失败最难发现。
> 3. **成本从 0.5h 涨到 2–3h，本身就说明它不是"顺手做掉"的小项。**
>
> ### 替代方案：补分派契约测试（✅ 2026-12-13 已做）
>
> `tests/test_command_dispatch.py`（23 条）。用 AST 读出分派条件，对条件表达式
> 求值，断言"给定输入命中哪个分支"——测的是**行为**不是实现形状，
> 将来真要换表，这些测试照样通过。
>
> 钉住的契约：
> - `/q` `/quit` `/exit` 三个别名都走退出分支，且分支内是 `break` 不是 `continue`
> - `/resume`（精确）与 `/resume <id>`（前缀）是两条分支，精确在前
> - `/sessions del X` 命中 `/sessions` 分支，靠子命令二次判断
> - `/mode` 的 `==` 和 `startswith` 两种写法都命中
> - **handler 收到原始大小写的 `user_input`**，不是 `.lower()` 后的版本
>   （`/skills show Foo` 里 `Foo` 大小写敏感 —— 重构时最容易丢掉这点）
> - 16 个命令分支都可到达；分支数变化时测试会提醒同步改 `print_help()`
>
> 变异测试 4/4 抓到：`/sessions` 提到 `/resume` 之前（8 failed）/
> 删掉 `/q` 别名（2 failed）/ 删掉 `/mode` 精确匹配（1 failed）/
> handler 收到小写版（1 failed）。
>
> ### 将来真要做表时的形状（不是普通 dict）
>
> - **精确匹配**一张字典：`/help` `/reset` `/tools` `/quit` 及其别名
> - **前缀匹配**一张按长度**降序**排序的列表：保证 `/resume ` 先于 `/resume`、
>   `/sessions del` 先于 `/sessions`
> - `/mode` 单独一个特例（`== or startswith`）
> - **handler 必须收到原始 `user_input`，不是小写版**
>
> ### 顺带：抽两段内联逻辑（✅ 2026-12-14 已做）
>
> `main.py` 里真正的复杂度不在扁平 if 链，而在两段内联逻辑：
> - `/history del` 里的 `_mark_tool_block` —— 按 `tool_calls` **整组增删**，
>   防止留孤儿触发 400（协议不变量）
> - `/sessions del` 里的"删当前会话并 `reset()`"
>
> 这两处是唯一碰协议不变量的地方，提成函数顺手就测得了。**排在分发表之前。**
>
> **已抽出**（2026-12-14）：
>
> | 原名 | 新函数 | 签名 |
> |---|---|---|
> | `_mark_tool_block`（嵌套在 REPL 里） | `tool_block_indices` | `(history, idx) -> set[int]` |
> | `/sessions del` 内联分支 | `delete_session_command` | `(agent, session_id) -> list[str]` |
>
> 两个关键点写进了 docstring：
> 1. **整组增删**：删 tool 响应要连带父 `assistant(tool_calls)` **和全部兄弟**，
>    只删一半会让剩下的成孤儿 → API 400
> 2. **删除顺序**：先 `delete_session` 再 `reset` —— 反过来会拿不到
>    `current_session_id`，删错对象
>
> 验证：`tests/test_inline_commands_extracted.py` 16 条，
> 变异测试 4/4 抓到（只删第一条兄弟 3 failed / 不连带父 3 failed /
> 顺序颠倒 1 failed / 删任何会话都 reset 3 failed）。
> 全量 1143 passed。

**明确不做**:core 拆多文件(injections.py 等)——编排职责天然集中,
拆分引入跨文件状态传递,收益一般风险偏高。

**预警线**:core.py > 1500 行,或注入族再增 2 个以上 → 再考虑拆
"injections 模块"。

> **⚠️ 2026-12-13 更新：预警线已被越过，本条结论随之失效。**
>
> `core.py` 现为 **2387 行**（写这段时的 1225 行 → 超预警线 **59%**），
> 注入族 6 段（cwd / workspace / skills / memories / lessons / datetime）。
> 按本文自己定的判据，**"再考虑拆"的条件已经成立**。
>
> 与 `next-steps-2026-12-08.md` P1-3 的「建议拆 `injections.py` / `interrupt.py`」
> **不再矛盾** —— 后者晚三个月，依据正是"已超预警线"。两份文档现在是一致的：
> 当时不拆是对的，现在该拆。
>
> 具体拆分方案见 `quality-review-2026-12-12.md` §2.2：
> `injections.py`（六段注入与缓存顺序）/ `interrupt.py`（监听器 + 检查点 + InputSource）
> / `learning.py`（纠正与错误反思钩子）/ `runtime.py`（锁/用量/落库/日志），
> core 只留循环与编排，目标 800 行以内。
> **不变量：`chat()` 仍是唯一入口，单点收口不能因为拆文件而破。**
