# 四区 Context Assembler 设计 v1（2026-12-15 · 草稿，待作者定）

> ⛔ **【已归档 · 不再作为指导文件】（2026-12-15）**
> 作者决定**推翻现有所有四区/Zone 4 设计**。本文件**仅保留作过程记录**，
> **不再作为设计依据**；后续可能删除。
> 新的设计（若有）另行起草 —— **不要拿本文当起点**。
>
> **这份文档是什么**：`context-assembler-prep.md` 的 A 段（那 6 个必答问题）**的作答**。
> 它是一份**设计的第一版** —— 不是调研、不是现状盘点。
>
> **前情**：
> - 四区的**出处**是 12-08 的调研（`90-research/system1-and-context-assembly-eval.md` §2.3，**只有 10 行概念**）
> - **现状**见 `dec15tasks/context-assembly-current-state.md`（8 个 `llm.chat()` / 6 个 `_inject_*` / 四区对照 / 范围 bug）
> - **教训**见 `91-experiences/history-fallback-valid-but-unfounded.md`（「有效但不成立」）
> - **准备**见 `dec15tasks/context-assembler-prep.md`（A 表六问 + A' 判据）
>
> **状态**：列了 **6 个必答**作答；**还有 7 个「没答的 / 要你定的」**（§8）—— 那些是 v2 才能补的。

---

## 0. 一句话

**把「每轮发给模型的消息是怎么拼的」从「6 个 `_inject_*` 各自往 `history[0]` 塞」
变成「一个有四个区、按区装配、每区有边界和预算的层」。**

---

## 1. 那 6 个必答（`prep.md` A 表）

### Q1. 为什么要有区？区的边界按什么划？

**答：现在有两条约束在打架，区的划分是这两条的折中结果。**

| 约束 | 说明 |
|---|---|
| **prompt cache 前缀匹配** | 改一个字节 → 后面的全部按未命中计费（**¥3.0/M vs ¥0.1/M，30 倍**）。→ 内容是**越稳定越往前** |
| **每轮内容的变化性** | 有些内容每轮都变（记忆、教训），有些从不变（工具说明、技能索引） |

**所以区的判据 = 「这内容多久变一次」**：

| 区 | 变化频率 | 为什么在那 |
|---|---|---|
| **Zone 1 静态前缀** | 进程内不变 | 永远命中缓存 |
| **Zone 2 固化历史** | 只追加（除压缩外） | 追加不破坏已有前缀 |
| **Zone 3 可替换** | 每轮可变 | 必须放在**所有稳定内容之后** |
| **Zone 4 旁路** | 不参与主前缀 | 另一条独立的调用链 |

> **⚠️ 一个我核实到的事实**：现在的「静态前缀」比想象中**短得多**——
> 我在 `tests/test_skills.py` 里看到的那条「system 为**逐字节不变**」测试
> 只在**空记忆**的隔离环境下成立（`run_script` 用空 session）。真正有记忆时，
> 变化点在「`已知事实(记忆):`」这一行 —— 也就是说**记忆后面的所有内容（含教训）每轮都被打碎**。
> （测试 `test_skills_prefix_stable_and_turn1_no_memory_turn2_retains` 断言的正是「到记忆之前的部分稳定」）
>
> → 这意味着：**现在 Zone 1 的有效范围 = `build_system_prompt()` + cwd + workspace + 技能索引**；
> 记忆/教训/日期都在它后面 → **它们每轮变，就会把后面的全部废掉**。
> **这本身就是一个该修的问题**（Zone 3 挪到 Zone 2 之后 = 解决它）。

### Q2. 一个内容「放哪区」的判据

**答：按「变化/归属」两问**：

```
这份内容 —— 不是「每轮对话的一部分」吗？

 ├─ 不是，它是「这次运行/这个进程」的固定设定        → Zone 1（静态前缀）
 ├─ 是，它是「这轮对话说过的东西」（只增不改）        → Zone 2（固化历史）
 ├─ 是，但它是「按需拼出来的、会变的信息」          → Zone 3（可替换）
 └─ 不是主对话要的，是「另一条调用」的输入          → Zone 4（旁路）
```

**现在 6 段注入 + 6 个旁路的归属**：

| 内容 | 现在在哪 | 判据下应在 |
|---|---|---|
| base system（工具列表+使用规则+环境信息） | `history[0]` | **Zone 1** |
| 技能索引 | `history[0]` 追加 | **Zone 1** |
| 当前工作目录 | `history[0]` 追加 | ⚠️ 每轮刷新（但**同进程内几乎不变**）→ Zone 1 边缘 |
| 工作区约定（garage） | `history[0]` 追加 | **Zone 1**（内容固定） |
| 记忆（已知事实） | `history[0]` 追加 | **Zone 3** |
| 历史兜底片段（相关历史记录） | `history[0]` 追加 | **Zone 3** |
| 教训（已知教训） | `history[0]` 追加 | **Zone 3** |
| 今天日期 | `history[0]` 末尾 | **Zone 3** |
| 对话 + 工具结果 | `history[1:]` | **Zone 2** |
| 旁路 6 个（expand_query / 抽取 / 教训生成 / L2 摘要 / 改进×2） | 各自 `messages=[...]` | **Zone 4** |

**⚠️ 现在的形态**：Zone 1 和 Zone 3 **全挤在 `history[0]` 里**（用 `_inject_section` 的 marker + 位置区分）。
**设计要的是**：Zone 3 挪到 **Zone 2 之后**（即 `history[1:]` 的末尾之后、本轮 user 之前）。

### Q3. Zone 3 到底放哪？

**答：放在 `history[1:]` 之后、本轮 user 消息之前。**（设计文档 12-08 的原话：「放在 Zone 2 之后、或紧邻本轮最新输入之前」）

**为什么**：
- 它在 `history[0]` 里 = 每轮改记忆 → **把后面整个 `history[1:]` 的缓存都打碎**（30 倍价差）
- 挪到后面 = 它变了只影响**它自己**（后面的 user 消息本来也是新的）

**⚠️ 代价（要说清）**：
- 挪走以后，**system 消息（`history[0]`）变成纯静态**——**这反而让「system 逐字节不变」变成真的**（现在那条测试只在空记忆下绿）
- 但 **`messages` 序列的形状变了**：现在 `[system, user, assistant, ...]`；改后是
  `[system, <Zone2 历史>, <Zone3 动态段>, user, ...]` → **Zone 3 段的 role 是什么？**
  - 若用 `system` → 多个 system 消息（OpenAI 格式允许？要查）
  - 若用 `user` → 会被当成"用户说的"
  - 要定（见 §8 Q7）
- **压缩器会对它做什么？** 现在的 compressor 按 `role='user'` 数轮次、按前缀折叠 →
  Zone 3 的 segment 可能会被 L2 摘要吃进去（要定：压缩时该跳过 Zone 3 吗？）

### Q4. 区的预算/长度上限谁管？

**答：现在是各自行定；设计要「**一个地方记账**」。**

现状（各自定）：

| 区/段 | 现预算 | 在哪 |
|---|---|---|
| 记忆（已知事实） | **400 字符** | `core.MEMORY_BLOCK_BUDGET` |
| 历史兜底（相关历史记录） | **200 字符** | `core.py:2147` 硬编码 `> 200` |
| 教训 | **≤5 条** | `core.py:1954` `picked[:5]` |
| 技能索引 | **≤15 条** | `skills_manager.MAX_SKILLS` |
| 其它（cwd/workspace/日期） | 无 |

**设计 v1 的建议**：
- **不急着改数字**（把现有的 400/200/5/15 照搬）
- 但**要把它们收进一个地方**（比如 `ZoneBudget` 常量表），
  **并让 Assembler 打印一行总账**（每区用了多少 / 预算多少）
- **为什么重要**：现在没人知道「这一轮发给模型的东西一共多大」——
  每段自己管自己，加起来可能超（没有统一的上限）

### Q5. Zone 4 的边界：什么算「旁路」？

**答：Zone 4 = 「不是主对话，但用同一个 LLM 的调用」** —— 共 6 个：

| # | 调用 | 现在怎么拼 messages |
|---|---|---|
| 1 | `expand_query`（每轮 1 次） | `[system=EXPAND_PROMPT, user=问句]` |
| 2 | 记忆抽取 | `[system=EXTRACT_PROMPT, user=整段对话（每条截 500 字）]` |
| 3 | 教训生成 | `[user=prompt（触发文本 200 字）]` |
| 4 | L2 摘要 | `[user=摘要 prompt]` |
| 5 | 改进提案 | `[user=prompt（错误统计+样本）]` |
| 6 | 生成新文件内容 | `[user=prompt（原文件全文）]` |

**Zone 4 的设计意图（12-08 §2.3 原话）**：
「不走主对话前缀，按任务类型自由挑选最小上下文片段（如最近 1 轮消息 + 报错日志 + 目标源码）」

**v1 建议：不急着改这 6 个的拼法** —— **先定「边界」**：
- 哪些**属于** Zone 4（以上 6 个）
- 哪些**不属于**（例如 `/improve` 两个是手动命令 → 算不算？）
- **Zone 4 的规矩**：可以挑任何片段，但**绝不能影响主对话的 `history`**（现在确实没影响）

（「按任务挑最小片段」是 Zone 4 的**目标**，可以 v2 再做）

### Q6. 不变量的清单

**答：这几条不许破（我按现状盘点的依据列）**：

| # | 不变量 | 现在的实现 | 为什么不能破 |
|---|---|---|---|
| 1 | **`chat()` 是唯一入口**（单点收口） | `chat()` 的 `try/finally` 里做落库/清理 | 09-16 确立；所有出口都要覆盖 |
| 2 | **`self.history` 是「发送侧唯一真相」** | `llm.chat(messages=strip_meta(self.history))` | 现在是这样；改后要定义新的「真相」在哪 |
| 3 | **发出去的消息序列必须是合法的 OpenAI 格式** | `_repair_history` + `_validate_history`（tool 配对） | 不合法 API 会 400 |
| 4 | **静态前缀逐字节稳定** | `test_system_prompt_is_stable_across_turns` 等 | prompt cache 30 倍价差 |
| 5 | **每轮只会变的东西排在最后** | `test_volatile_field_is_last_in_system` | 同上 |
| 6 | **`history[0]` 永远是 role=system 的第一条** | 多处（`_validate_history` 也查它） | compressor 的校验要求 |
| 7 | **压缩后仍是合法的、有序的** | `compressor._validate_history` | 同上 |

---

## 2. 现在的形态 vs 设计的形态

```
现在：
  history = [ system( base + cwd + workspace + skills + 记忆 + 历史片段 + 教训 + 日期 ), user, assistant, tool, ... ]
              └──────────────────── 全部在 history[0] ────────────────────┘
  旁路 6 个：各自 messages=[...]

设计（四区）：
  Zone 1  静态前缀      : base system + 技能索引 + 工作区约定      （不变）
  Zone 2  固化历史      : 对话 + 工具结果              （只追加）
  Zone 3  可替换        : 记忆 / 历史片段 / 教训 / 日期  （在 Zone 2 之后）
  Zone 4  旁路          : 6 个独立调用                （不碰主前缀）
```

---

## 3. 这条改造「会不会白做」——三个我核到的坑

### 坑 1：现在「静态前缀」的有效范围，比设计以为的小

（已核实，见 Q1 的⚠️）—— 记忆一变，`history[0]` 里它后面的（教训、日期）**全废**。
→ **这反而是这次改造的一个「顺带收益」**：Zone 3 挪出去了，静态前缀才真的稳。

### 坑 2：Zone 3 挪走，要改「压缩器」

`compressor._validate_history`（`compressor.py:393`）要求：「首条 role=system」+「role 只能
system/user/assistant/tool」+「assistant 带 tool_calls 后必须紧跟 tool」+「tool 必须命中 pending」。

**核实**：它**只查首条是不是 system**，**中间插一条 role=system 是允许的**（不报错）。
**但**有一条会在意：**若 tool_calls 的 pending 还没清（assistant 带了 tool 但还没回 tool），
中间插任何非 tool 消息 → false**。所以 Zone 3 若插在「assistant(tool_calls) 与 tool 之间」会失败
（正常情况不会插那儿，但**必须明确 Zone 3 的插入点**，见 §8 Q8）。
→ **另一方面**：`_summarize_prefix` 在数「轮」（`compressor.py:229`）——
它按 `role == 'user'` 且**不带 `_meta.synthetic`** 的消息计数。
**Zone 3 的段若用 role='user' 就会被当成一轮**（→ 影响 L2 的切点）。
所以 **Zone 3 的段不宜用 role='user'**。
**好消息**：压缩器自己的「摘要消息」**已经用 role=system**（`compressor.py:255` 的注释：
「摘要消息 role=system:避免与最近轮第一条 user 消息连续」）→ **中间出现 role=system 是有先例的**。

### 坑 3：**测试面很大**

- 48 个测试文件 import core；**27 处直接调 `DummyAgent` 私有方法**
- `test_skills.py` 那 3 条关于「前缀稳定/顺序」的测试，现在断言的是「`history[0]` 的字符串里某段在某段之前」
- 改后 `history[0]` 会**变纯** → 这些断言全要重写

---

## 4. 「怎么证明它按我们的理解在起作用」（A' 判据第 4 条）

**设计 v1 的验收要能「变红」**：

| 要锁的不变量 | 怎么测（现在有吗） |
|---|---|
| Zone 1 不再变（多轮内有记忆时） | 新增：**有记忆时** 两轮 `history[0]` 仍逐字节一致 → **现在做不到**（记忆在 system 里） |
| Zone 3 在 Zone 2 之后 | 新增：断言 `messages` 序列的区序 |
| Zone 4 不碰主前缀 | 新增：调一次旁路后 `history` 不变 |
| 预算统一 | 新增：每区用的字数 ≤ 表里的值；且**总账**能打印 |
| 历史兜底不搜已发内容 | 新增：`seq <= len(history)` 的命中被跳过（那个 bug 的回归测试） |

---

## 5. 这份 v1 的「没答的 / 要你定的」（7 个）

| # | 问题 | 我的倾向 | 需你定 |
|---|---|---|---|
| **Q7** | **Zone 3 的段用什么 role？** | **倾向 `system`**（先例：压缩器的摘要消息也是 `role=system`，`compressor.py:255`）—— 但需确认 OpenAI/DeepSeek 是否接受「中间多个 system」 | ⬜ |
| **Q8** | **Zone 3 的「位置」是 `history[1:]` 末尾、还是本轮 user 之后？** | 12-08 原文说「Zone 2 之后、或紧邻本轮最新输入之前」——两种，**要选** | ⬜ |
| **Q9** | **compressor 遇到 Zone 3 怎么办？** | L2 摘要只摘 Zone 2 的段、**跳过 Zone 3**（否则每轮变的东西被摘进去） | ⬜ |
| **Q10** | **Zone 1 里「cwd」算静态吗？** | cwd 会变（如果用户 cd）→ 应属 Zone 3（现在它在 Zone 1 里） | ⬜ |
| **Q11** | **Zone 4 要不要同时做「按任务挑最小片段」？** | **v2**（太大）；v1 只定边界 + 不动现有 6 个 | ⬜ |
| **Q12** | **要不要为「Assembler」新建模块/类，还是先改 `core.py` 里的函数？** | 新建（但等设计定）——**这就是「要不要拆 core」的回答** | ⬜ |
| **Q13** | **这个改造要不要等「拆 core」？** | **不用等**（设计定完再决定拆什么）——见 prep 的排序 | ⬜ |

---

## 6. 下一步

**v1 到这里**。等作者定 §5 那 7 个（Q7~Q13）。
定了之后：把 v1 补成 **v2（可开工的）** → 那份再进入实现阶段。

---

## 7. 出典

- 四区概念：`docs/90-research/system1-and-context-assembly-eval.md` §2.3（12-08）
- 现状：`docs/dec15tasks/context-assembly-current-state.md`
- 准备清单：`docs/dec15tasks/context-assembler-prep.md`
- 教训：`docs/91-experiences/history-fallback-valid-but-unfounded.md`
- 现在的「前缀稳定」测试：`tests/test_skills.py:342`、`:368`、`:397`
- `_inject_section` 的段移除规则：`core.py:1665`
- 压缩器校验：`compressor._validate_history`
