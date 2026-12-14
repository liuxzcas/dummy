# 1111 条测试为什么没抓住这些 bug — 测试盲区复盘

> 项目：dummy-agent
> 日期：2026-12-14
> 性质：**不是"测试写得少"的复盘，而是"测试写得不少但盲区很集中"的诊断**
> 素材来源：2026-12-12 ~ 12-14 的实际修复提交（`4424793` / `c94cc2e` / `d7efea1` / `e4a0e6e`）、
> `pending-designs-2026-12-12.md`（外部体检）、`quality-review-2026-12-12.md`、变异测试记录

---

## 一、这份文档要回答什么

到 2026-12-14，项目有 **1,111 条测试、15,490 行测试代码**，与 14,374 行生产代码的比例是 **1.08 : 1**。投入不算低。

但 12-12 ~ 12-14 这三天修出的关键 bug，**发现时测试全是绿的**：

| bug | 修复时测试数 | 类型 | 若不修的后果 |
|---|---|---|---|
| `write_file` 用 `startswith` 判"项目内" | **899 全绿** | 安全边界 | `D:\Engineering\dummy_old\x` 被判成项目内，跳过确认直接写 |
| `arg_guard` 把合法参数判成截断 | **912 全绿** | 可用性 | 写模板/正则/CSS 时文件不落盘，模型收到假的"被截断" |
| `MISSING_TOOL_REPLY` 被判成"成功" | **921 全绿** | 语义一致性 | 占位文案与 `NOOP_MARKERS` 前缀不匹配 |
| `arg_guard` 白名单挡住整个判定 | **931 全绿** | **保护机制自身失效** | terminal 走正则兜底时**连判都不判** |
| `finish_reason` 全库零引用 | **931 全绿** | 缺失功能 | 输出被截断 → 拿残缺参数执行 → 静默出错 |

这份文档回答一个问题：**为什么这些测试一个都没抓到？**

---

## 二、这些 bug 集中在四个面

### 面 1：边界条件只测了"里面"，没测"边上"

`write_file` 原来这样判"目标文件在不在项目里"：

```python
project_root = os.path.abspath(os.getcwd())
in_project   = full_path.startswith(project_root)      # write_file.py:283
```

而 `D:\Engineering\` 下正好有 `dummy.worktrees`、`dummy_old` 这类兄弟目录 —— **这个项目的工作方式会真的撞上**。

现有测试用的是两类输入：

```
项目内:  <root>/core.py            ← 测了
项目外:  <tmp_path>/x.txt          ← 测了（但那是完全无关的路径）
```

**缺的是第三类：前缀相似但不等于。**

| 输入 | `startswith` | 应该 |
|---|---|---|
| `D:\Engineering\dummy\core.py` | True | 项目内 ✓ |
| `D:\Engineering\dummy_old\x.txt` | **True** | **项目外（应确认）** |
| `D:\Engineering\dummy2\y.txt` | **True** | **项目外** |
| `D:\Engineering\dummy-backup\z.txt` | **True** | **项目外** |
| `D:\Engineering\dummyX\b.txt` | **True** | **项目外** |

**5 条里 4 条误判，一条测试都没覆盖。**

### 面 2：保护机制本身没有测试

`arg_guard` 修复前有 20 条测试，**全部在测 `looks_truncated()` 这个内部函数**：

```python
def test_truncated_strings_detected():
    for s in ['{"content": "abc', ...]:
        assert looks_truncated(s)
```

而真正决定"拦不拦"的是 `guard()`，它的第一行是：

```python
def guard(tool_name, raw, parsed, missing=None, parse_strategy=None):
    if tool_name not in TOOLS_WITH_PARTIAL:      # ← 白名单
        return None                              # ← 整个判定在这里被关掉
```

**没有任何一条测试断言"这个工具该不该被拦"。**

于是：`looks_truncated` 本身工作正常、20 条测试全过，但 **terminal 这个最高频工具从来没被保护过**。

**测了零件，没测装配。**

### 面 3：断言只验"有没有结果"，不验"结果对不对"

有一条测试叫 `test_other_tools_not_saved`，原文：

```python
def test_other_tools_not_saved(garage):
    """白名单:terminal 等工具不产生 partial(当前边界)。"""
    raw = '{"command": "echo hi'          # 截断,但不在白名单
    assert arg_guard.guard("terminal", raw, {"command": "echo hi"}) is None
    assert not (garage / "_partials").exists()
```

**这条测试把 bug 写成了规格。**

它断言"terminal 返回 None"，而"返回 None"正是 bug —— 表示这个调用**根本没被判过**。

更值得警惕的是：`MISSING_TOOL_REPLY`、`startswith` 判定这些地方也是同样形态——**测试作者与代码作者是同一套心智模型，测试就把错误的心智模型一起固化了**。

### 面 4：跨模块的一致性没人管

| 常量 A | 常量 B | 谁保证一致？ |
|---|---|---|
| `session_store.MISSING_TOOL_REPLY`（`[结果未知] ...`） | `lessons.NOOP_MARKERS`（`["[未执行]", "[结果未知]"]`） | **没有人** |
| `llm.last_truncated`（新增） | `core.py` 的拦截判断 | 修复前**不存在** |
| `write_file` 的 `project_root`（`getcwd()`） | `self_improve.PROJECT_ROOT`（`__file__` 目录） | **没有人** |

`MISSING_TOOL_REPLY` 前缀带冒号 `[工具结果缺失:...]`，与 `NOOP_MARKERS` 里任何一条都不匹配 —— **一条跨文件测试就能发现，但不存在**。

---

## 三、为什么没查出来：三个根因

### 根因 1：测试按"函数"组织，不按"用户可见行为"组织

```
tests/test_arg_guard.py        测 looks_truncated / save_partial / truncate_message
tests/test_write_file.py       测 overwrite / append / line 模式
tests/test_session_store.py    测 add / search / delete
```

**每个文件测自己那一层，全对。**

但"用户让模型写文件 → 结果写到了兄弟目录"这条**跨 `core.py` → `tools/write_file.py` → `workspace.py` 的完整路径**，没有一个测试从入口走到出口。

按函数组织的测试，天然看不见**模块交界处的假设不一致**。

### 根因 2：测试数据来自"作者认为的正常输入"

`looks_truncated` 的测试用例：

```python
'{"content": "abc',                        # 引号未闭合
'{"path": "a.py", "content": "def f():',   # 结尾无 }
```

**全是"一眼看出是坏的"。** 而我实测发现真正会误判的是：

```
'{"a": "多余 } 括号"}'       合法 JSON，解析成功，但花括号总数不配平 → 判截断 ✗
'{"a": "{{ item }"}'         同上 ✗
'{"a": "body { color: red;"}' 同上 ✗
```

**"看起来正常、实际触发 bug"的输入，一条都没有。**

12 个场景里 3 个误判 —— 都不是精心构造的极端 case，而是**写模板、写正则、写 CSS 时会自然出现的内容**。

### 根因 3：没有从"运行日志"反推测试

这几个 bug 全都有**事前信号**，全都被忽略了：

| 信号 | 说明什么 |
|---|---|
| `garage/_partials/` 堆着 write_file 的"截断证据" | 有内容被反复判成截断 |
| `arg_guard.py:60` 注释：「14097 字符的参数**在 6 个不同会话里以完全相同内容失败**」 | 已知反复失败，但当成"模型的问题" |
| `session.db` 里 15 条"任务进度"型记忆 | 记忆库在被当进度本用 |

**证据都在盘上，但没人把它变成测试用例。** 注释里那句话是最刺眼的——它记录了"同一个输入反复失败 6 次"，却没人问"是不是判定逻辑错了"。

---

## 四、还有一类 bug：不是"没测出来"，是"根本没功能"

`finish_reason` 全库零引用 —— `max_tokens` 用尽时输出被截断，代码**完全不知道**。

这不是测试的问题：**1,111 条测试保的是"已实现的东西不坏"，保不了"该有的东西没有"。**

这类只能靠**对照**发现：
- 对照同类项目做了什么（`pending-designs` / `quality-review` 两份外部体检文档就是这么来的）
- 对照自己的设计文档看哪些"写了但没落地"（`pending-designs` 找出的 20 项未实施设计）

**所以这两份体检文档的价值，不在"挑错"，而在于它们覆盖了测试永远覆盖不到的那一面。**

---

## 五、对日后设计测试用例的启发

### 启发 1：给每个"边界判定"配一组相似输入

凡是代码里出现 `startswith` / `endswith` / `==` / `in` / `is_relative_to` / 路径比较的地方，测试必须包含：

```
正确值          dummy/core.py
同前缀兄弟      dummy_old/x
短前缀          dumm/x
长前缀          dummy2/x
大小写差异      DUMMY/core.py
尾部分隔符      dummy/core.py/
跨根            /other/x（或 E:\other）
```

**这次 `write_file` 就该这么写，实际只测了前两行。**

### 启发 2：测"装配"至少和测"零件"一样多

```
零件测试：looks_truncated('...') == True        ← 有 20 条
装配测试：guard('terminal', ...) is not None    ← 有 0 条
```

**规则：一个函数有 N 个前置判断（白名单 / 开关 / 早退），至少要有 1 条测试走完整路径到出口。**

可以用 AST 静态检查辅助：统计每个 public 函数的前置 `return` 数量，与针对它的"完整路径测试"数量做对比。

### 启发 3：断言"为什么"，不只断言"是什么"

```python
# 弱：断言返回值 —— 可能被别的分支兜住
assert is_tool_error(MISSING_TOOL_REPLY) is True

# 强：断言机制 —— 文案一改就报警
assert any(m in MISSING_TOOL_REPLY for m in NOOP_MARKERS)
```

本次修复就是按这条加的 `test_missing_reply_prefix_matches_noop_markers`。

### 启发 4：为"两个模块必须一致"的常量建立对偶测试

| 规则 | 写法 |
|---|---|
| A 产出字符串、B 要匹配 | 一条测试同时 `import` 两个模块，直接断言匹配 |
| A 计算路径、B 也用路径 | 一条测试断言两个函数结果相同 |

**已经存在的先例**：`tests/test_project_root.py::test_workspace_and_self_improve_agree`。

### 启发 5：用真实日志反推测试用例

```bash
# 定期跑，都是免费的、真实的输入样本
grep -c "截断" garage/_partials/*.json
sqlite3 session.db "SELECT fact FROM memories WHERE length(fact) > 280"
grep "反复失败\|完全相同内容失败" *.py      # 代码注释里的"已知异常"
```

**代码注释里记录的"已知异常"，是最容易被忽略的测试线索来源。**

### 启发 6：变异测试应成为交付门槛

本轮自己做变异测试，抓到 **4 次"测试写了但抓不住"**：

| 变异 | 为何抓不住 |
|---|---|
| 把 `is_inside_project` 退回 `startswith` | 变异锚点**同时匹配到了 `is_inside_garage`**，改错了地方 |
| `arg_guard` 第一版测试 | 用源码字符串匹配，**被注释里的同名字符串骗过** |
| `test_other_tools_not_saved` | **锁的是错边界**（断言 bug 行为） |
| `TestRunRecord` 的 `[0/0]` 断言 | 断言写太宽，`[1/None]` 也能通过 |

**这些不跑变异是绝对发现不了的** —— 测试全绿不代表测试有效。

---

## 五之二、两个更典型的例子（2026-12-14 外部 review 抓到的）

这份文档写完之后不到一天，同一个仓库里又出现了两个同款错误。
它们比上面那些例子**更典型**，因为**测试主动伪造了前提**。

### 例子 A：测试把 bug 测成了规格（`/archive`）

```python
# tests/test_archive_command.py（错误版本）
def test_apply_keyword_in_text(self, store):
    _add_session(store, "old-0001", days_ago=...)
    M.handle_archive_command("/archive apply", store)   # apply 默认 False
    assert _count_sessions(store) == 0                  # 断言已执行
```

这条测试断言的正是 bug 行为：纯函数**从文本里自己猜出** `"apply"` 并执行了。
而主循环第一句正是这么调的 —— **那时用户还没被问 y/N**。

用户选 N 后提示「已取消，什么都没改」，但数据早已改变（实测会话数 1→0）。

**这条测试为什么永远绿**：它测的是"功能生效"（执行了），
而不是"功能没越界"（没确认就不该执行）。

**修完之后的断言反过来**：

```python
def test_apply_keyword_in_text_does_not_execute(self, store):
    M.handle_archive_command("/archive apply", store)   # apply=False
    assert _count_sessions(store) == 1, "纯函数不该自己从文本里猜出要执行"
```

### 例子 B：测试伪造前提（`_truncation_streak`）

```python
# tests/test_finish_reason.py（错误版本）
def test_escalates_on_repeat(self, monkeypatch):
    monkeypatch.setattr(arg_guard, "_truncation_streak",
                        arg_guard.REPEAT_HINT_THRESHOLD)   # ← 手搓前提
    msg = agent._truncation_block_message(fake, "length")
    assert "连续第" in msg
```

它直接把计数器设成阈值，**只测了渲染分支**。

而当时真正的 bug 是：**没有任何代码递增这个计数器** ——
`finish_reason` 拦截在 `core.py:902` 就 `continue`，那一轮走不到
`guard()`（唯一的递增点）。于是升级文案在真实路径上是死代码。

**恰好在这个功能最需要它的场景里失效**：模型撞上限 → 收到同一条消息
→ 原样重发 → 再撞上限，可以一直循环到轮次预算耗尽。

**修完之后的断言**：

```python
def test_escalates_on_repeat(self):
    # 真跑：同一轮里连撞两次
    agent.chat("测")
    tool_msgs = [m["content"] for m in agent.history if m.get("role") == "tool"]
    assert "连续第" not in tool_msgs[0]
    assert "连续第" in tool_msgs[1]      # ← 没递增就红
```

### 这两个例子的共同点

| | 例子 A | 例子 B |
|---|---|---|
| 测试在证明 | 执行了（功能生效） | 渲染了（功能生效） |
| 实际该证明 | 没确认不该执行（边界） | 计数真的递增了（机制） |
| 为什么永远绿 | 断言的正是 bug | 前提被手工伪造 |

**共同点不是"粗心"，是它们都在证明功能生效，而不是证伪。**

### 可复用的动作

每新增一道"门"（拦截、暂停、驳回、确认），**顺手在注释里写一行**：

```
把 <哪一行> 删掉 → <哪条测试> 会红
```

写不出来，说明这道门没有测试守着。

12-12 那三个 bug 就是靠变异测试抓出来的，这套习惯已经验证过有效 ——
只是当时没用到新写的门上。

---

## 六、如果只记三条

1. **边界输入要和正确输入一样多**
   凡是 `startswith` / 路径比较 / 相等判定，测试必须覆盖"同前缀、短前缀、大小写、跨根"。

2. **测装配不亚于测零件**
   有白名单 / 开关 / 早退的函数，必须有一条测试走完整路径。`arg_guard` 的白名单把整个判定关掉了，20 条零件测试一条都没发现。

3. **变异测试是唯一能发现"写了但抓不住"的手段**
   本轮靠它抓出 4 次失效断言。测试全绿 ≠ 测试有效。

---

## 七、一个反问：测试数量本身是不是问题

1,111 条测试、跑一次 128 秒（串行）。

**答案是：数量不是问题，分布是问题。**

- 20 条测 `looks_truncated` 的边界形态，**0 条**测 `guard()` 的装配
- 多个测试文件各自测自己的函数，**0 条**测跨模块契约
- 62 个测试文件里，**没有一个是"从用户命令入口走到出口"的**

**下一步如果要改测试策略，优先级应该是：**

| 优先级 | 动作 | 理由 |
|---|---|---|
| 高 | 补"装配路径"测试（跨模块、从入口到出口） | 本轮 5 个 bug 全在这条盲区里 |
| 高 | 变异测试纳入常规 | 唯一能验证"测试是否真的有效"的手段 |
| 中 | 边界输入生成规则化（路径/前缀/大小写） | 可脚本化检查 |
| 中 | 跨模块常量一致性对偶测试 | 已知的 3 处，可枚举 |
| 低 | 继续增加单函数测试数量 | 边际收益最低 |

---

## 附：本轮修复清单与验证方式

| 提交 | 修复 | 测试 | 变异 |
|---|---|---|---|
| `4424793` | `write_file` 项目根不依赖安装位置/启动目录 | `test_project_root.py` 21 条用例 | 3/3 |
| `c94cc2e` | `arg_guard` 截断判定改看解析策略 | `test_arg_guard.py` +14 条用例 | 3/3 |
| `d7efea1` | `MISSING_TOOL_REPLY` 换 `[结果未知]` 前缀 | `test_interrupt_semantics.py` +3 条用例 | 2/2 |
| `e4a0e6e` | `finish_reason` 四路判据 + 白名单解耦 | `test_finish_reason.py` 21 条用例 | 4/4 |
| `722d3e8` | 分派契约测试（替代分发表） | `test_command_dispatch.py` 23 条用例 | 4/4 |

**合计新增 82 条用例（参数化展开后），分布在 4 个新测试文件（62 个测试函数）与 3 个既有文件的追加；变异测试 16/16 全部抓到。**

| 新增测试文件 | 测试函数 | 用例（含参数化） |
|---|---|---|
| `test_project_root.py` | 13 | 21 |
| `test_finish_reason.py` | 21 | 21 |
| `test_command_dispatch.py` | 15 | 23 |
| `test_archive_command.py` | 13 | 13 |
