# Dummy Agent

一个带持久记忆与自主学习能力的 LLM Agent:工具调用循环 + 上下文压缩 + 全文搜索 + 跨会话记忆 + 技能系统 + 错误学习 + 计划与判据 + 自我改进。

> EN: [README.md](./README.md)  |  最新变化: [WHATS-NEW-DEC3.md](./WHATS-NEW-DEC3.md)

## 快速开始

**1. 克隆并进入目录**

```bash
git clone https://github.com/liuxzcas/dummy.git
cd dummy
```

**2. 配置环境变量**(Windows 用户建议设为用户级环境变量,或直接启动时输入)

| 变量 | 必填 | 说明 |
|------|------|------|
| `DUMMY_API` | 是 | API Key(DeepSeek / OpenAI / 其他兼容服务均可) |
| `DUMMY_AGENT_BASE_URL` | 否 | API 地址,默认 `https://api.deepseek.com` |
| `DUMMY_AGENT_MODEL` | 否 | 模型名,默认 `deepseek-v4-flash` |
| `DUMMY_BASH_PATH` | 否 | git-bash 路径(terminal 工具用;默认指向开发机已验证路径,其他机器自动回退 WSL/cmd) |

> 本项目兼容**任何 OpenAI 格式的 LLM API**(DeepSeek / OpenAI / Ollama 本地 / vLLM 等),只需配置上述变量。前提:服务端支持 tool calling。

**3. 安装依赖**

```bash
# Windows
python -m pip install -r requirements.txt

# Linux / macOS
python3 -m pip install -r requirements.txt
```

> **Ubuntu 23.04+**:`pip install` 可能报
> `externally-managed-environment`(PEP 668 保护)。改用 venv 即可 ——
> 依赖会装在项目内的 `.venv/`,不污染系统:
>
> ```bash
> python3 -m venv .venv
> source .venv/bin/activate
> pip install -r requirements.txt
> ```

> **可以忽略的 warning**:`WARNING: The script dotenv is installed in
> '/home/<用户>/.local/bin' which is not on PATH`。它说的是**命令行入口
> 脚本**没进 PATH,与 Python 模块无关 —— dummy 用的是 `import dotenv`,
> 不受影响。(唯一区别:想在命令行直接敲 `pytest` 得改成 `python3 -m pytest`。)

**4. 启动**

| 平台 | 命令 |
|------|------|
| Windows | 双击 `start.bat`(自动检测 git-bash 供 terminal 工具使用) |
| Linux / macOS | `bash start.sh`(或 `./start.sh`) |
| 通用 | `python main.py` / `python3 main.py` |

可选启动参数:

| 参数 | 作用 |
|------|------|
| `--autopilot` | 工具确认全部自动批准(危险命令仍拦截,`/p` 仍有效) |
| `--mode=A` / `--mode=B` | 计划里「推断」的处理方式。**A**(默认):摆出来,继续干。**B**:摆出来,等你回一句 |
| `--trace` | 输出诊断 —— 每一行是谁打的、什么时候打的 |

`start.sh` 会先进入项目目录、探测可用的 Python(`python3` → `python`)、
检查依赖,再启动 —— 保证运行产物都落在项目内。

启动后直接输入文字对话即可,agent 会自动调用工具。每轮回答后显示用量统计(模型/本次/累计/缓存命中率/成本/窗口占用)。

> **首次运行**会交互式询问 API Base URL / 模型名(如果没用环境变量或 `.env` 配置过)。

## 基本命令

| 命令 | 作用 |
|------|------|
| `/search <关键词>` | 全文搜索历史对话与折叠原文(支持中英文) |
| `/memories` | 查看已记住的事实;`/memories del <id>` 删除 |
| `/skills` | 列出技能;`/skills show <name>` 看全文;`/skills del <name>` 删除 |
| `/lessons` | 列出学到的教训;`confirm <id>` 验证;`del <id>` 删除;`retire <id>` / `restore <id>` 退役/恢复(Phase 3 Step 5);`-a` 含已退役 |
| `/improve <工具名>` | 自我改进:分析该工具错误,提案修复(需批准,改坏自动回退) |
| `/mode [a\|b\|status]` | 切换「推断」的处理方式(A=标注后继续,B=停下来等) |
| `/workspace` | 查看 garage 工作区;`/workspace clean` 清空 |
| `/history` / `/history del <序号>` | 查看当前会话记录 / 删除某条 |
| `/sessions` / `/sessions del <id>` | 列出会话 / 删除会话(级联清理其数据) |
| `/resume` | 恢复最近一次会话 |
| `/reset` | 开启新会话 |
| `/tools` | 列出可用工具 |
| `/help` | 查看全部命令 |

## 记忆管理(/memories)

对话结束时会自动抽取值得长期记住的事实(写入时蒸馏:同类合并、精确值保留、冲突覆盖),下次会话按需注入。`/memories` 用于查看和管理:

```
/memories
🧠 记忆 (3 条):
  [3] [偏好·用户明说] 用户偏好中文交流 (conf=0.9, hits=4, 来自 a1b2c3d4)
  [2] [项目·模型推断] 测试框架为 pytest (conf=0.8, hits=2, 来自 9f8e7d6c)
  [1] [技术·用户明说] 部署环境为 Linux (conf=0.7, hits=0, 来自 9f8e7d6c)
```

| 字段 | 含义 |
|------|------|
| `[id]` | 记忆编号,删除时使用 |
| `[category]` | 分类:偏好 / 项目 / 技术 / 其他 |
| `· 来源` | **谁说的** —— `用户明说` / `模型推断` / `来源不明`(2026-12-02 之前的老数据) |
| `conf` | 置信度(0~1) |
| `hits` | 被注入使用的次数 |
| `来自` | 来源会话 id(前 8 位) |

**为什么区分来源**:模型做错了一件事之后,会把自己错的做法**记成"你的偏好"**
存起来 —— 下次新对话读到,当成你的要求照做,错一次错一辈子。

实测(2026-12-01):模型自己编了一套排版规格,存成 `[偏好] conf=0.95`。
现在抽取时必须标来源,代码兜底把没标的降级为 `模型推断`,「偏好」强制来自用户。

## 计划与判据

复杂任务开工前先写计划,交活前再自查:

```
## 目标       一句话说清交付什么
## 读到的     亲眼看到的事实,附出处(哪个文件、哪一行)
## 推断       自己推出来的结论、没核实过的假设
## 步骤       每步带判据:命令: / 量: / 计数:
```

- **读写有专用模式** —— `write_file(path="_plan.md", plan=True, ...)` 和
  `read_file(plan=True)`。路径和文件名由工具决定(按会话隔离),模型不用猜。
- **「读到的」和「推断」必须分开** —— 只读了半截的事实和自己编的结论混在一起,
  看起来一模一样。分开写,没核实的前提在造成 45 轮返工之前就能看见。
- **推断检查点** —— 计划里有推断时,在第一个工具间隙摆出来。A 模式标注后继续,
  B 模式停下来等你回。检查点**从不判断推断对不对** —— 那归你和模型。
- **预算提醒** —— 工具调用预算过半时,告诉它已经用了几次。实测(2026-12-03):
  没有这个提醒,它做完 3 份交付物全留在工作目录里没交出去。

## 技能系统(/skills)

把重复流程固化为可复用技能,agent 按任务自动选择使用:

- **技能格式**:SKILL.md(YAML frontmatter: name/description/type + 步骤正文);**原子技能**(单能力,跨流程复用)+ **工作流技能**(steps 引用原子技能,轻量编排)
- **触发方式**:每轮对话 system prompt 注入技能索引(名称+描述);LLM 判断任务匹配 → read_file 读取技能全文 → 按步骤执行
- **创建技能**:直接说"把 XX 固化为技能" → agent 走 create-skill 流程(访谈边界 → 生成 → 自动校验 → 保存),新技能立即可用
- **预置技能**:create-skill(创建技能)/ search-literature(检索文献)/ organize-notes(整理)/ write-summary(成稿)/ literature-review(文献综述工作流)

## 错误学习(/lessons)

从错误中吸取教训,避免重犯:

- **生成**:用户纠正(检测强纠正信号)或工具执行错误时,即时反思生成一句话规则教训
- **注入**:任务开始时按相关性检索注入(≤5 条),pending 教训标注"待验证"
- **管理**:`/lessons` 查看(已退役的不显示);`/lessons confirm <id>` 确认有效;hits ≥2 自动转正;`/lessons del <id>` 删除
- **适用条件与退役**(Phase 3 Step 5):每条教训带一个 `applies_when`(模型生成时写,注入时一并展示)——
  这样当依赖的环境变了(如"30 秒超时上限"变成 120 秒),**模型自己看得出该规则已不适用**。
  代码不解析它(判断归模型)。过时的可以用 `/lessons retire <id>` 退役
  (保留记录、不再注入;`/lessons restore <id>` 恢复)。
  `hits` 现在只记**检索命中**(不再含保底填充的凑数条目)。

## 自我改进(/improve)

用户监管下修复自身缺陷(如工具反复报错):

- **检测**:工具错误率 ≥3 次且 >30% 时,自动提示"输入 /improve X 可分析修复"
- **流程**:`/improve <工具名>` → LLM 只读根因分析(提案:改动清单+验证计划)→ **你批准** → 修改 → 自动验证(语法→导入→pytest→启动门)
- **安全**:改坏自动回退(git 双保险)+ 记教训;禁止区文件(.git 等)永不触碰;修改记录在 `logs/self-improve.jsonl`

## 打断与确认

- 普通模式下，terminal / read_file 按提示确认；write_file 新建、覆盖及追加交付文件均在写入前确认，输入 `y` 允许、`n` 拒绝，diff 预览支持 `d` 查看全文。内部 `_plan.md` 是运行时计划元数据，沿用免确认规则；预览模式仍禁止写入。
- Windows 控制台或 Linux 前台交互终端（含分配了 TTY 的 SSH 连接）可输入 `/p` 停止后续派发，或输入 `/status` 查看当前阶段。已启动的操作可能继续，模型请求不保证能取消。
- 忙时提交普通正文会在安全边界交给模型重新判断。停止后尚未发送的补充可用 `/inbox` 查看、`/inbox send` 发送或 `/inbox clear` 清空。暂存仅在本次进程内有效。
- 中文输入法的 `、p`、`／p`、`。p` 也支持。入口不支持忙时监听时会显示提示，工具确认时仍可使用 `/p`。
- `--autopilot` 自动批准工具确认，危险命令拦截与已接收的停止仍然生效。

Linux 使用 `bash start.sh`，也可通过 `bash start.sh --mode=B` 或 `bash start.sh --autopilot` 传入启动参数。用 `bash start.sh --help` 查看命令。忙时按回车提交，使用终端原有的行编辑和回显。管道、重定向输入和没有前台 TTY 的环境不启用忙时监听，不会抢读脚本输入。可设置 `DUMMY_NO_INTERRUPT_LISTENER=1` 关闭监听。

## 按需补查

模型可通过只读工具 `lookup_context` 补查当前记忆、可见历史片段和本会话的运行摘要。每轮最多三次，新增正文合计最多 2400 字符。多条表述需要核实，若仍缺少依据，应保留未知或询问用户。补查工具不会自动替用户作出决定。工具参数和状态会进入会话，返回的参考正文只在本轮请求中临时提供。

## 暂停、恢复与核实操作

| 命令 | 作用 |
|---|---|
| `/p` | 只打断本轮。已启动的操作仍可能产生影响 |
| `/pause` | 保存当前会话的暂停决定，重启后仍生效。以保存成功的回执为准 |
| `/resume <会话编号>` | 恢复对话、控制状态和当前工具配置，不自动继续 |
| `/continue` | 解除暂停，等待下一条用户指令。不会重做工具调用 |
| `/cancel` | 取消当前会话的后续执行，不撤销既有影响。用 `/reset` 新开会话 |
| `/activity` | 在本地查看当前会话近期的工具回执、输入版本变化和文件检查范围，不调用模型 |
| `/task` | 查看当前目标、版本和补充。未设定时仍可正常聊天 |
| `/task set <目标>` | 在空闲时为本会话设定一个持久目标，不启动操作 |
| `/task new <目标>` | 挂起当前任务，插入一个空白任务。先用 set 建立首个任务 |
| `/task list` | 查看前台任务和挂起任务的编号、版本及目标 |
| `/task switch <编号>` | 挂起当前任务，选回另一个任务。切换本身不会执行操作 |
| `/task back` | 挂起当前任务，沿插入顺序返回上一级。用 `/task list` 查看返回顺序 |
| `/task back preview` | 返回上一级并为其开启仅预览 |
| `/task done` | 手动标记当前任务已完成并返回上一级，无上一级时进入空闲 |
| `/task cancel` | 取消当前任务并返回上一级，不取消整个会话，不撤销已发生的效果 |
| `/task history` | 列出本会话已完成、已取消的任务编号和目标 |
| `/task independent <输出路径>` | 明确本轮待写文件与已提示的变化无关。仅限下一轮首次写入指定路径，不能跳过目标自身的版本检查或审批 |
| `/task amend <编号> <完整新目标>` | 修订挂起任务并清空其旧补充，保持当前任务不变 |
| `/task preview on [编号]` | 开启仅预览。省略编号作用于当前任务，也可指定挂起任务。模型只可读取文件、查看任务回执 |
| `/task preview off [编号]` | 解除仅预览。不会自动执行或批准操作 |
| `/task revise <完整新目标>` | 替换当前目标并清空此前附加的补充，请写全仍适用的要求 |
| `/task clear` | 移除当前任务编号、目标、补充及文件版本记录，原编号不可切回；保留当前对话、实际文件与未决操作 |
| `/recovery` | 查看当前会话状态、未决操作的工具、时间、编号和可用回执摘要 |
| `/resolve <操作编号>` | 手工核实外部结果后登记已核实。不会自动重试或解除暂停 |

例如，输入 `/task set 检查 Atlas 配置`，再发出具体请求。空闲时用 `/task new 整理周报` 插入工作。用 `/task list` 找到原编号，先用 `/task preview on <编号>` 限制原任务，再用 `/task switch <编号>` 返回。单说“只预览”不会打开强制限制。模式随任务保存，新建任务默认关闭。恢复时会在本地核对有版本回执的文件，详见[文件复核与预览边界](docs/08-runtime/acceptance/M6.4-recovery.md)。

显式任务使用独立的相对工作目录，暂停自动读写全局记忆和教训、跨会话历史补查。首次 set 保留现有对话，new 从空白对话开始。clear 保留当前对话并恢复普通检索，若需返回其他任务应直接 switch。此功能不能隔离绝对路径、外部系统或手动管理命令。详见[任务切换说明](docs/08-runtime/acceptance/M6.3-switching.md)。

`/activity` 只显示历史里仍可定位的记录。创建和改写依据文件工具提交前的目标状态，不能排除外部并发修改。读取版本号来自当时的文本文件字节，语法检查只适用于当次写入。未跟踪、历史缺失、命令退出或文件后来还原都不能单独证明期间是否修改过内容。

例如，提交请求后程序异常退出，恢复时先用 `/recovery` 检查未决记录，再到原系统核实请求是否已受理。结果仍未知时保留记录。存在未决操作时，该会话不再派发模型工具。核实后可用 `/resolve` 处理对应编号。若已暂停，还需用 `/continue` 解除暂停并明确下一步。

使用同一数据库的其他会话也会检查未决写入。写入或编辑同一文件会被拦下，能确定目标不同的文件仍可写。终端命令、旧版未记录目标的写入等按可能冲突处理。其他会话可继续只读补查。遇到阻塞请先等原操作结束，必要时按提示恢复原会话核实。含未决操作的会话须核实后才能删除。此保护只覆盖经过同一数据库登记的工具调用，无法阻止外部程序修改文件。

暂停和取消作用于当前会话的 Agent 执行。它们不能取消已发出的远端请求，也不会冻结本地管理命令。忙时可提交 `/pause` 和 `/cancel`，其他管理命令在空闲时使用。旧库首次打开会补充控制字段和未决操作表。旧版混合提示无法可靠拆分时，使用当前规则并提醒重新说明自定义要求。

## 项目结构

```
main.py           入口(CLI)
core.py           Agent 编排(对话循环 + 注入 + 学习 + 检查点)
llm.py            LLM 客户端(OpenAI 兼容)
interaction_mode.py  A/B 模式开关(推断检查点怎么处理)
stale_locks.py    启动时清理持有进程已退出的会话锁
tools/            内置工具(terminal/read_file/write_file/web_search/web_extract/read_image)
turn_context.py   计划解析 + 每轮事实(判据/前提/预算)
arg_guard.py      工具参数被截断时的证据保全与提示
session_store.py  SQLite 存储 + FTS5 全文搜索(消息/归档/记忆/教训)
memory.py         记忆抽取(写入时蒸馏 + 来源标注)
lessons.py        教训生成(错误学习)
skills_manager.py 技能管理(SKILL.md 解析/校验/索引)
self_improve.py   自我改进(检测/提案/验证门/回退)
compressor.py     上下文压缩(L1 折叠 + L2 增量摘要)
retention.py      会话归档与体积治理
skills/           技能库
tests/            pytest 测试套件(~1000 项,全 mock 零成本)
docs/             设计文档与报告
```

## 文档导航

**从这里开始:[`docs/README.md`](./docs/README.md)** —— 完整导航,按开发阶段组织(文件夹顺序 = 时间先后)。

- **最新变化**(白话,不涉代码):[`WHATS-NEW-DEC3.md`](./WHATS-NEW-DEC3.md)
- **开发演进史**(为什么是现在这样):`docs/00-overview/development-history.md`
- **Phase 4 实现报告**(计划机制 / 推断检查点 / 记忆来源,以及催生它们的事故):
  `docs/07-phase4-proactive/phase4-implementation-report.md`
- **总体设计**(含 §2「判断的归属:哪些给代码,哪些给模型」):
  `docs/00-overview/design-zh.html` / `design.html`
- 设计研究:`docs/03-phase3-learning/phase3-research.md`
- 记忆系统设计:`docs/02-phase2-memory/memory-system.md`
- 全文搜索设计:`docs/02-phase2-memory/fts-search.md`
- 回归测试:`python -m pytest tests/ --ignore=tests/manual`(全 mock 零成本)。
  串行约 150 秒;日常开发用 `-n 8 -m "not timing"` 约 52 秒(需装 `pytest-xdist`)。
  4 条断言真实耗时的测试打了 `timing` 标记、不能并行 —— 它们被排除在并行之外,
  所以提交前仍要跑一次完整的串行全量。

## 常见问题

**启动时提示输入 API Key?** 设置 `DUMMY_API` 环境变量即可跳过。

**装了 requirements 却报 `ModuleNotFoundError: No module named 'dotenv'`?**
依赖装到了**另一个 Python** 下,和跑 dummy 的解释器不是同一个。解法:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

关键是 `python3 -m pip`(而不是裸 `pip`)—— 它能保证 pip 和解释器属于同一套环境。

**出现 `WARNING: The script X is installed in '~/.local/bin' which is not on PATH`?**
可以忽略。它说的是**命令行入口脚本**没进 PATH,与 Python 模块无关 ——
`import dotenv` 不受影响。(唯一区别:想在命令行直接敲 `pytest` 得改成 `python3 -m pytest`。)

**输入时无法正常编辑 —— 退格中文只擦掉半个字、方向键光标不动?**(Linux/macOS 已修,见下)

`input()` 只有在 **`import readline` 之后**才有完整的行编辑;
否则会退回 tty canonical 模式 —— 它按"列"计算,不懂 UTF-8、不懂宽字符
(汉字占 2 列,而它只擦 1 列)。dummy 现在会自动导入(`main.py`),
并且把提示符里的 ANSI 码用 `\001`/`\002` 包住,
让 readline 不把它们计入宽度。

- **Linux / macOS**:CPython 内置,无需安装。
- **Windows**:CPython 不提供(`readline` 是 POSIX 库的绑定)。
  `requirements.txt` 会自动装 `pyreadline3`。不装 dummy 也能跑,
  只是提示符里没有行编辑。
  **已知局限**:pyreadline3 不处理 CJK 字符宽度,
  所以中文输入时的光标对齐可能仍有轻微偏差。

**每次发消息都报 `TypeError: process() takes no keyword arguments`?**
你的 `openai` 被升到了 3.x,而它依赖 **`httpx2`**(注意结尾的 2 ——
它是 pydantic 团队接手的 httpx 新版,包名不同)。截至 `httpx2` 2.13.1,
它的 `_decoders.py` 调用 Google 版 `brotli` 时传了一个关键字参数,
而那个 C 扩展不接受。三种解法任选:

```bash
pip install -r requirements.txt     # 锁 openai<2(推荐)
pip uninstall brotli                # 或:去掉那条坏分支
pip install brotlicffi              # 或:让 httpx2 走正确的分支
```

`requirements.txt` 现在给每个包都配了上界,原因见该文件顶部的注释。

**想换模型/换服务?** 设置 `DUMMY_AGENT_BASE_URL` 和 `DUMMY_AGENT_MODEL`:

```bash
set DUMMY_AGENT_BASE_URL=http://localhost:11434/v1
set DUMMY_AGENT_MODEL=qwen2.5:7b
python main.py
```

**本地 ollama/vllm 统计准吗?** 成本显示"本地 (无 API 成本)",窗口按模型映射自动调整。

**测试要花钱吗?** `pytest` 套件全部 mock,零 API 成本。
