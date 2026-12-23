# PR #3（FromPxyTermux）与当前代码库现状对比

> **2026-12-18 二次核对（本轮更新之后）**：工作区又改了 17 个文件（＋3 个未跟踪），
> 其中 **§3 的 P0 三项（检查点 P/Q 出循环、B 模式 `/p` 捕获）已修**，并加了 5 条回归测试
> （`tests/test_interrupt_stops_loop.py` 末尾，parametrize 含 `/p`）。
> 二次核对结论、三版本对照见 **§5**；§1 表里 1/2/3/5/25 已改 ✅、4 改 ⚠️。
> **这批修复还没提交**，只在工作区 —— `7c4abb9` 和 `main` 上仍是旧代码。
>
> 基线说明：本文逐条对照的是本地检出分支 `feat/memory-subsystem-design`（`7c4abb9`，2026-12-18）；
> `main` 停在 `32ce748`（2026-12-15），该分支比 main 多 18 个提交、差异仅在 `core.py` 与
> `session_store.py` 等 memory 相关文件，**结论对 main 同样适用**（见下方·对照基准）。

- 对比对象：`FromPxyTermux:dummy:main` 的提交 `32ba354`（2026-12-04，16 files changed，PR #3）
- 对照基准：本地检出的 `feat/memory-subsystem-design` 分支 `7c4abb9`（2026-12-18，`feat(memory): MIG-6 …`）
  ＋ 17 个未提交的工作区修改（memory 相关 ＋ 本轮 P0 修复）。**不是 `main`**：`main`（= `origin/main`）停在
  `32ce748`（2026-12-15）；该分支领先 main 18 个提交，差异只有 `core.py`（±141 行，memory 模块）
  ＋ `session_store.py` ＋ `memory*.py` ＋ 测试/文档 —— `tools/`、`main.py`、`input_layer.py`、
  `prompt.py`、`self_improve.py` 与 main **逐字节相同**。
- 行号说明：§1 表中「修好前」的行号以 `7c4abb9` 为准（core.py 在 main 上只偏 2 行：检查点 P
  `core.py:1075`、检查点 Q `core.py:1087`、`_gate_on_inferences` `core.py:2361`、
  `raise InterruptSignal` `core.py:2422`、`_repair_history` `core.py:1430`、
  `except InterruptSignal` `core.py:1017` / `2046`）。
  **本轮工作区（未提交）的 core.py 行号另算**（见 §5，如 `core.py:1110` / `1114` / `1109-1112`）。
- 方法：逐文件比对 PR diff 与 HEAD 源码；把 PR 里新增的两条 `chat()` 端到端测试
  拿回工作区上**实际跑了一遍**（临时文件跑完已删），复现与否见 §4
- 核查日期：2026-12-18（二次核对见 §5）

## 0. 一句话结论

PR #3 的改动拆成 26 条逐项对比（见 §1 表）。

- **二次核对后（2026-12-18 本轮更新，工作区未提交，仅此一份）**：**✅ 13 条已实现（含本轮刚修的 5 条）、
  ⚠️ 4 条部分/换了形态、❌ 9 条仍未解决**。§3 的 P0 三项已修（检查点 P/Q 移出工具循环、
  B 模式 `/p` 包了 try/except），还剩 6 个问题（P1 terminal 三条、P2 三条）+ 1 个轻微缺口。
- **7c4abb9 / main（本轮更新之前；main 至今如此）**：✅ 8 条、⚠️ 3 条、❌ 15 条（9 个问题），
  其中 3 个 P0 缺陷有 2 个实测复现过（见 §4）。**本轮修复未提交 → main 上 P0 三项仍存在。**
- 本轮更新前，「结论对 `feat/memory-subsystem-design` 和 `main` 都成立」（两者涉及的源文件相同，
  差异只在 memory 模块与 session_store）。本轮未提交改动动了 `core.py`、`prompt.py`、
  `tools/read_file.py`、`turn_context.py`、`main.py`，因此**二次核对的 ✅13 只对本地工作区成立**；
  main 上的状态仍是 ✅8 / ⚠️3 / ❌15。
- 未解决的 6 个问题全在 `tools/terminal.py`（sh 分支 / reset_session_cwd / atexit）和
  `main.py` `/memories` 来源标签、`tools/__init__.py` write_file 描述；详见 §3。

---

## 1. 总览表（PR 每一项 → 当前代码现状）

图例：✅ 已实现（含更强）　⚠️ 已实现但换了形态　❌ 未解决

| # | PR#3 改动 | 状态 | 证据（行号 = 7c4abb9 工作区；main 行号见 §0 注） |
|---|---|---|---|
| 1 | core：检查点 P 从工具循环内层移到「整批 tool_calls 回注完」之后 | ✅ | **本轮工作区已修**：`core.py:1110`（for 循环外，`core.py:1106-1112`）；修前在 `core.py:1077` 循环内 |
| 2 | core：B 模式 gate 里输入 `/p` → 捕获 `InterruptSignal`，转入检查点 B 统一收尾 | ✅ | **本轮工作区已修**：`core.py:1109-1112` try/except InterruptSignal → `interrupt_triggered = True`；PR 原版 e2e 测试复跑 passed（§4） |
| 3 | core：B 模式输入说明 / `n` 不再插进 assistant(tool_calls) 与 tool 之间 | ✅ | **本轮工作区已修**：gate 移到批末（`core.py:1106-1112`）；新测试 `test_batch_results_survive_plan_gate_and_interrupt` 断言 tool 结果 == ["first","second"] |
| 4 | core：gate 改过历史后补一次 `_persist_history()` | ⚠️ | 本轮工作区 gate 之后**没有**立即 `_persist_history()`（PR 在 `core.py:1024` 有）；正常路径下一轮 LLM 响应后落库（`core.py:955` 等），只有崩溃/resume 才丢这条合成消息 |
| 5 | core：检查点 Q（`[预算]` 提醒）移到批末 | ✅ | **本轮工作区已修**：`core.py:1114-1123`，条件改为 `turn >= self.max_tool_turns // 2 and self.history[-1]["role"] == "tool"` |
| 6 | core：`resume_session` / `reset` 调 `terminal.reset_session_cwd()` | ❌ | `git grep reset_session_cwd HEAD` 为空 |
| 7 | input_layer：`/mode`、`/workspace` 加入 `KNOWN_COMMANDS` | ✅ | `input_layer.py:57`（还多了 `/archive`） |
| 8 | tests/test_input_layer：白名单参数化同步 | ✅ | `tests/test_input_layer.py` 已含 `/mode` `/workspace` |
| 9 | main：`/memories` 输出加来源标签（用户明说 / 模型推断 / 来源不明） | ❌ | `main.py:938-943` 无 `source`；`core.py:147` 的 `SOURCE_LABEL` 只用在注入段 `core.py:1786` |
| 10 | tests：`test_memories_cli_shows_source_labels` | ❌ | `git grep` 无此名 |
| 11 | prompt：`os_info` 按 `sys.platform` 给（macOS / Linux/POSIX） | ✅ | `prompt.py:180-182`（commit `0c6584d`，且 win32 还多加了 `/c/...` 路径提示） |
| 12 | self_improve：`_generate_new_content` 把原文件内容放进 prompt | ✅ | `self_improve.py:151,156-157`（commit `cfde061`；并加强为「共 N 行 / N 字符」锚） |
| 13 | self_improve：导入门支持子包 dotted module（`tools.terminal`） | ✅ | `self_improve.py:199-203` |
| 14 | tests：`test_generate_new_content_includes_original` / 子包导入门测试 | ✅ | `tests/test_self_improve.py:164`；子包测试改名为 `test_verify_change_subpackage_import_and_pytest_ignore`（:145） |
| 15 | write_file：新增 `mode="patch"`（`old_text` 唯一匹配替换） | ⚠️ | 未做成 write_file 的 mode；**能力由独立工具 `edit_file` 承担**（`tools/edit_file.py`，commit `9d39af3`，12-14，12-15 补齐编码/无变化早退） |
| 16 | write_file：`_read_existing_text` 自适应解码 + 写回保留原编码/换行 | ⚠️ | `tools/write_file.py:143 _read_existing`；append/line 保留编码+换行（commit `32ce748`，`tests/test_write_file_encoding.py`）；**overwrite 仍转 utf-8**，但改为先警告（`tools/write_file.py:359-362`，有测试） |
| 17 | registry：patch 模式允许 `content=""` 通过必填检查 | ✅ | `tools/registry.py:347` `allow_empty = {"content"} if tool_name == "write_file"`（无条件放行，比 PR 更宽） |
| 18 | tools/__init__：write_file 描述改「四种模式」并去掉「（UTF-8 编码）」 | ❌ | `tools/__init__.py:88` 仍写「支持三种模式」；`:93` 仍写「只能写入文本内容（UTF-8 编码）」——**现已不实**（append/line 会保原编码） |
| 19 | terminal：cwd 临时文件按 PID 隔离 | ✅ | `tools/terminal.py:401 _cwd_file_path()`（commit `e5cd518`，`tests/test_terminal_features.py:723` 起 4 条测试） |
| 20 | terminal：`atexit` 注册清理 cwd 文件 | ❌ | `grep atexit tools/terminal.py` 为空 |
| 21 | terminal：新增 `reset_session_cwd()` | ❌ | 无（同 #6） |
| 22 | terminal：`_marked_command` 支持 `"sh"` 分支（`pwd -P` + `$?` 还原） | ❌ | `tools/terminal.py:561` 只认 `git-bash` / `cmd`，其余原样返回命令（不记 cwd） |
| 23 | terminal：`terminal_handler` 的 shell_kind 按平台给（非 Windows 无 bash 时用 `sh`） | ❌ | `tools/terminal.py:669` 仍是 `"git-bash" if _find_bash() else "cmd"` |
| 24 | tests：`test_write_patch_and_encoding.py`（134 行） | ❌ | 无 patch 故无此文件；edit_file 有自己的 `tests/test_edit_file.py` |
| 25 | tests：test_plan_gate 两条 `chat()` 端到端（B 模式 /p 不崩 + 配对完整） | ✅ | **本轮工作区加了等价测试**（不是原名）：`tests/test_interrupt_stops_loop.py` 末尾 `test_batch_results_survive_plan_gate_and_interrupt`（parametrize `n`/`基线有误`/`/p`）＋ `test_budget_keeps_real_result_in_next_request`（parametrize 4/100） |
| 26 | tests：terminal 三条（pid 命名 / reset_session_cwd / marked sh） | ⚠️ | pid 一条已有等价测试（`test_path_contains_pid` 等 4 条）；后两条缺 |

小计（二次核对后）：26 条中 **✅ 13 条、⚠️ 4 条（#4 #15 #16 #26）、❌ 9 条**（归为 §3 剩余 6 个问题 ＋ 1 个轻微缺口）。
（本轮更新前为 ✅ 8 / ⚠️ 3 / ❌ 15。）

---

## 2. 已实现（含以更强方式实现）的要点

- **prompt 平台信息、self_improve 两处、input_layer 两个命令、registry 空串放行**：与 PR 同义或更强，已在 main。
- **write_file 的编码/换行保留**：main 用 `_read_existing()` 做了同类事，并**多做了**：
  overwrite 会先警告「这次写入会把文件从 gbk 转成 utf-8」，append/line 保留原编码+CRLF，
  写失败会清理 `.hermes-tmp`。
- **patch 模式 → edit_file**：main 把「按内容定位替换」做成了独立工具 `edit_file`
  （`old_string`/`new_string`，唯一匹配约束同 PR，且 12-15 又补了 GBK、无变化早退、编码写不进的报错）。
  write_file 的 `mode` 枚举没扩，而是工具分工：新建/覆盖 → write_file，局部改 → edit_file。
- **terminal cwd 按 PID 隔离**：main 用函数 `_cwd_file_path()`（便于 monkeypatch 测试），比 PR 的模块常量更好测。

---

## 3. 未解决清单（要在 main 上补的）

> **二次核对更新（2026-12-18 本轮）**：P0（3.1、3.2、3.3）**已在本地工作区修好**（未提交），
> 3.9 的前两条测试也补上了。下面保留原文记录；**当前仍未解决的**是 P1（3.4–3.6）＋
> P2（3.7、3.8）＋ 3.9 的 terminal / memory 两条测试。详见 §5。

### P0 — ✔ 已在本轮工作区修复（修前实测复现的缺陷，core.py）

> 3.1–3.3 三条**现在都已修**（见 §5 证据）。下面的行号/现象是「修前」记录。

**3.1 检查点 P 在工具循环内层 → B 模式 `/p` 抛异常（#1、#2）**
- 位置：`core.py:1077` `self._gate_on_inferences()`，在 `for tool_call in …` 循环体内。
- `_gate_on_inferences()`（`core.py:2410`）在 B 模式下看到 `/p` 就 `raise InterruptSignal()`，
  但这一行**没有 try/except**（全文件的 `except InterruptSignal` 在 `core.py:1019` 和 `2044`，都不覆盖此处）。
- 实测：把 PR 的 `test_mode_b_interrupt_inside_chat_does_not_crash` 放到 main 上跑 → **FAILED**，
  异常是 `tools.registry.InterruptSignal: 用户 /p 打断`（`core.py:2410`）。
- 修法：同 PR——`_gate_on_inferences()` 挪到「整批 tool_calls 全回注完」之后，
  包 `try/except InterruptSignal → interrupt_triggered = True`，落到检查点 B 做收尾。

**3.2 B 模式输入说明 / `n` 插在 assistant(tool_calls) 与 tool 之间 → 本轮 tool 结果被丢（#3、#4）**
- 同一位置。`_append_user_turn("[用户对推断的说明] …")` 在**当前 tool 结果还没回注**
  的时候就往 history 尾部追加 user 消息，结构变成
  `assistant(tool_calls) → user → tool`。
- 后果（本轮实测，`max_tool_turns=2` 跑完看 history）：
  下一轮 `_repair_history()`（`core.py:1432`，在 `core.py:846/855` 每次调 LLM 前跑）
  把这条 tool 消息当**孤儿**丢掉、补一条 `[结果未知] 这次调用的结果没有记录`，
  输出就是 `🔧 已自愈历史 tool 配对: 补 1 / 删孤儿 1`。
  也就是**那一批工具的真实结果模型看不到**（本轮 write_file 写计划、terminal 的输出均被丢）。
- 说明：PR 的第二条测试（`test_mode_b_explanation_and_budget_keep_tool_pairing_intact`）在 main 上
  **"通过"**，因为自愈在最终统计里把 `total` 修成 0 了——它测的是「自愈后合法」，
  没测「原始结果是否还在」。真正的损伤是结果被替换成占位。
- 修法：同 PR 挪到批末；另需补 gate 后 `_persist_history()`。

**3.3 检查点 Q（`[预算]` 提醒）也在循环内层（#5）**
- `core.py:1089`：`if turn == self.max_tool_turns // 2 and not self._budget_warned:` 之后
  `_append_user_turn(...)`，同样插在 assistant(tool_calls) 与 tool 之间 → 同上 3.2 的配对损坏与结果丢失。
- 修法：挪到批末（PR 的位置在检查点 B 之后、`continue` 之前），并 `_persist_history()`。

### P1 — 跨平台 / 会话隔离 / 终端（tools/terminal.py）

**3.4 非 Windows 且无 git-bash 时，shell 被当成 `cmd`（#22、#23）**
- `tools/terminal.py:669`：`_marked_command(command, "git-bash" if _find_bash() else "cmd")` —— 在 Linux/macOS 上
  `_find_bash()` 通常为 None，会拼 `cd > "file" 2>nul` 这种 **cmd 语法**；
  而 `_run_shell`（`tools/terminal.py:138`）实际已能识别 `sh`。
- 同时 `_marked_command`（`tools/terminal.py:561`）没有 `sh` 分支，其余分支 `return command` → 不记 cwd。
- 修法：同 PR——`shell_kind = "git-bash" if _find_bash() else ("cmd" if os.name == "nt" else "sh")`，
  并给 `_marked_command` 加 `shell_name in ("git-bash", "sh")` 的公共分支。

**3.5 切换 / 重置会话时不重置终端 cwd（#6、#21）**
- `resume_session`、`reset` 都没碰 `terminal._session_cwd` → 上一个会话的 `cd` 带到下一个会话。
- 修法：`tools/terminal.py` 加 `reset_session_cwd()`（只置 `_session_cwd = None`），
  `core.resume_session` / `core.reset` 里各调一次。

**3.6 cwd 临时文件无人清理（#20）**
- `_cwd_file_path()` 生成 `dummy-terminal-cwd-<pid>.txt` 但无 `atexit` 清理 → 进程退出后文件留在临时目录。
- 修法：`atexit.register(_cleanup_cwd_file)`（同 PR）。

### P2 — 显示 / 文档 / 测试缺口

**3.7 `/memories` 不显示来源标签（#9、#10）**
- `main.py:938-943` 只打 `[id] [category] fact (conf=…, hits=…, 来自 session)`，无 `source`；
  而 `core.py:147` 已有 `SOURCE_LABEL`（注入段 `core.py:1786` 已在用）。
- 影响：用户用 `/memories` 复盘时看不出哪条是「模型推断」。
- 修法：`main.py` 里 `SOURCE_LABEL.get(m.get("source"), "来源不明")` 拼到 category 后，并补测试。

**3.8 `write_file` 的工具描述已过时（#18）**
- `tools/__init__.py:88` 仍写「支持三种模式」；`:93` 写「只能写入文本内容（UTF-8 编码）」，
  但 `tools/write_file.py` 的 append/line 已按原编码写回（`write_enc = _enc`）。
  描述里也没有 `edit_file` 的分工提示（`edit_file` 自己的描述有，但 write_file 没写「局部改用 edit_file」）。
- 修法：把描述改成「三种模式 + 修改已有文件优先用 edit_file」，并删掉「（UTF-8 编码）」。

**3.9 缺的测试（#24、#25、#26）**
- `tests/test_plan_gate.py`：缺 PR 那两条 `chat()` 端到端（B 模式 `/p` 不崩、B 模式说明 + 预算提醒不破坏配对）。
  **这两条就是上面 3.1–3.3 的回归护栏**，建议连同修复一起加。
- `tests/test_terminal_features.py`：缺 `reset_session_cwd`、`_marked_command("ls","sh")` 两条。
- `tests/test_memory_source.py`：缺 `/memories` 来源标签那条（随 3.7 一起）。

---

## 4. 实测记录（2026-12-18，`feat/memory-subsystem-design` @ `7c4abb9` + 工作区改动）

把 PR 的 `tests/test_plan_gate.py` 末尾两条测试原样搬到 `tests/_tmp_pr3_check.py` 后：

```
test_mode_b_interrupt_inside_chat_does_not_crash            FAILED
  ← tools.registry.InterruptSignal: 用户 /p 打断   (core.py:2410)
test_mode_b_explanation_and_budget_keep_tool_pairing_intact  passed
  ← 但过程中输出「🔧 已自愈历史 tool 配对: 补 1 / 删孤儿 1」两次
    且 history 里该批 tool 的结果是「[结果未知] 这次调用的结果没有记录」
```

（临时测试文件跑完已删除，未留在仓库里。）

PR 分支本身的全量测试：`920 passed, 1 xfailed`（在 fork 的 32ba354 上本机跑过）。

---

## 5. 二次核对：三版本对照（2026-12-18 本轮更新之后）

### 5.1 三个版本是谁

| | 本地（「当前」） | main | PR #3（FromPxyTermux） |
|---|---|---|---|
| 引用 | `feat/memory-subsystem-design` @ `7c4abb9` ＋ 17 个未提交修改（＋3 个未跟踪） | `origin/main` @ `32ce748` | `FromPxyTermux/dummy:main` @ `32ba354` |
| 日期 | 2026-12-18 | 2026-12-15 | 2026-12-04 |
| 相对 | main 的直系后代：领先 18 提交，落后 0 | 与 PR 的 merge-base = `d8a2fe8`（12-03），之后 64 个提交 | 从 `d8a2fe8` 岔出，只 1 个提交 |
| 本机全量 pytest | **1329 passed, 1 xfailed** | **1243 passed, 1 xfailed** | **920 passed, 1 xfailed** |

  （本地/main 跑的是 `pytest -q --ignore=tests/manual`；PR fork 跑的是 `pytest -q`。  
  main 是在一个临时 `git worktree` 里跑的，跑完已删。）

- `git rev-list --left-right --count origin/main...HEAD` = `0	18`（本地领先 18、落后 0）。
- PR #3 与 main 的 merge-base 是 `d8a2fe8`（2026-12-03）：fork 在 12-03 的 main 上加 1 个提交，
  而 main 之后又走了 64 个提交 → PR **从未合并**。三者中只有 main 的提交在两条线上都认。
- 本地未提交（本轮更新）：17 个文件修改、3 个未跟踪（本文、`docs/99-scratch/现状说明.md`、
  `tests/test_memory_governance.py`）。

### 5.2 本地 vs main（18 提交 + 未提交）

18 个提交（`git log --oneline origin/main..HEAD`）全部是 memory 子系统 MIG-1..MIG-6：
`memory.py`、`memory_select.py`、`memory_subsystem.py`、`session_store.py`、`core.py`、测试与 docs。
**不动** PR #3 相关的 `tools/`、`input_layer.py`、`prompt.py`、`self_improve.py`（与 main 逐字节相同）。

本轮未提交改动（`git diff --stat`：17 files, +501/−278）里与 PR #3 有关的：
- `core.py`：**P0 修复**（见 §5.3）
- `turn_context.py`：分支查询回显保留、未改动的旧计划不再触发计划门（时间戳）
- `prompt.py`：新增两条规则（仓库对比要核实分支；被追问事实时直接答）
- `tools/read_file.py`：`bad_chars` 按选中行重算
- `main.py`：`/memories del` 走 `govern_forget`；删除会话时 P0 记忆保护
- `memory*.py` / `session_store.py`：memory 治理（与 PR #3 无关）

### 5.3 本轮更新后，PR #3 的 9 个问题还剩什么

**已修（工作区，未提交）**：
- 检查点 P/Q 已从 `for tool_call` 循环内挪到「整批 tool_calls 回注完」之后（`core.py:1106-1123`）；
  gate 外 `try/except InterruptSignal → interrupt_triggered = True`（`core.py:1109-1112`）；
  预算条件改为 `turn >= self.max_tool_turns // 2 and self.history[-1]["role"] == "tool"`（`core.py:1114`）。
- 新回归测试 5 条：`tests/test_interrupt_stops_loop.py` 的
  `test_batch_results_survive_plan_gate_and_interrupt[n|基线有误|/p]` 3 条 ＋
  `test_budget_keeps_real_result_in_next_request[4|100]` 2 条。
- 复跑 PR 原版的 e2e 测试（`test_mode_b_interrupt_inside_chat_does_not_crash`）→ **passed**（修前 FAILED）；
  该文件 `tests/test_interrupt_stops_loop.py` + `tests/test_plan_gate.py` 全过（34 passed）。
- 全量：**1329 passed, 1 xfailed**（本机，`--ignore=tests/manual`）。

**仍未修（6 个问题）**：

| 编号 | 问题 | 位置（未变） |
|---|---|---|
| 3.4 | 无 bash 时 shell 当 `cmd`；`_marked_command` 无 `sh` 分支 | `tools/terminal.py:669` / `:561` |
| 3.5 | `resume_session` / `reset` 不重置终端 cwd（无 `reset_session_cwd`） | `tools/terminal.py` 里没有这个函数 |
| 3.6 | cwd 临时文件无 `atexit` 清理 | `tools/terminal.py` 无 atexit |
| 3.7 | `/memories` 不显示来源标签 | `main.py:944-946` 仍只打 conf/hits/session |
| 3.8 | write_file 工具描述过期（「三种模式」「UTF-8 编码」） | `tools/__init__.py:88,93` |
| 3.9 | 缺 terminal 两条 / memory 来源一条测试 | 随 3.4 / 3.5 / 3.7 |

**一个小缺口**：gate 后**没有**紧跟 `_persist_history()`（PR 的 `core.py:1024` 有）；
正常路径下一轮 LLM 响应后就落库（`core.py:955` 等），只有中途崩溃 / resume 才会丢这条合成消息。

### 5.4 一句话

- **本地 = main ＋ memory 子系统 18 提交 ＋ 本轮未提交（含 P0 修复）**；
- **PR #3 = 12-03 的 main 加 1 个提交**（落后 main 64 个提交）；
- PR #3 的贡献在 `7c4abb9`/main 上为 8 条已实现 / 3 条换形 / 15 条未落实 → **本轮工作区修掉 P0 后为 13 / 4 / 9**。
  不必再从 PR #3 拿的：prompt、self_improve 两处、input_layer 两条、write_file 编码保留与 patch 能力
  （已有 edit_file）、terminal PID 隔离。
