# Dummy 代码审查 Bug 修复详细计划（2026-12-15）

> **状态**：✅ **已全部实现并验证（2026-12-15）** —— 全量测试 `1243 passed, 1 xfailed`；6 项缺陷、测试方案及变异守门（含 `_poll_loop` 退格与 `PRAGMA busy_timeout` 两条缺口补测）均已落地。
> **背景**：基于 2026-12-15 全项目代码走查与复现验证，本文档记录 6 项已确认 Bug/隐患的详细修复方案。
> **范围原则**：本次只修已核实的 6 项确定性缺陷（外加走查发现的配套边界），**暂不**实施 `core.py`/`session_store.py` 模块拆分、定价配置外部化等大型架构重构，控制单批变更风险与回归面。

---

## 总览表

| 编号 | 模块与位置 | 问题摘要 | 风险等级 | 预估规模 | 状态 |
|---|---|---|---|---|---|
| #1 | `core.py:2320-2335` | 正则兜底解析顺序 `.replace()` 破坏转义字符 | 低 | ~8 行 | ✅ 已实现 |
| #2 | `tools/write_file.py:443-471`（对齐 `tools/edit_file.py`） | 原子写回硬编码 UTF-8 且异常不清理 `.hermes-tmp` | 中 | ~35 行 | ✅ 已实现 |
| #3a | `core.py:386-402` | `_InterruptListener.pause()` 在无监听线程时每次空等 0.5s | 低 | 2 行 | ✅ 已实现 |
| #3b | `core.py:349-354` | 退格键未限制在当前未提交行内，可能误删上一行 `\n` | 低 | ~5 行 | ✅ 已实现 |
| #4 | `core.py:2042-2098` | `run_improvement()` 多文件修改时后续失败不回退前面已改文件 | 中 | ~30 行 | ✅ 已实现 |
| #5 | `session_store.py`（全文件 29 处连接 + `_ensure_schema`） | 7 处连接缺少 `try/finally` 关闭，且未启用 WAL 模式 | 中 | ~100 行 | ✅ 已实现 |
| #6 | `tools/registry.py:346-347` | `_missing_required()` 把 `""` 当缺参，无法创建空文件 | 低 | ~3 行 | ✅ 已实现 |

---

## #1 正则兜底 JSON 解析器的连续 `.replace()` 转义破坏

### 1. 改什么
- 目标：[core.py](file:///d:/Engineering/dummy/core.py#L2320-L2335) 中 `DummyAgent._parse_tool_arguments()` 的策略 3（`regex`）反转义逻辑。

### 2. 不改会怎样
- 当模型输出不合法 JSON（例如 `content` 含未转义引号）从而落入策略 3 时，当前代码按 `ESCAPE_MAP` 顺序逐个调用 `v.replace(escaped, actual)`：
  1. 先执行 `v.replace("\\n", "\n")`、`v.replace("\\r", "\r")`、`v.replace("\\t", "\t")`、`v.replace('\\"', '"')`；
  2. 最后执行 `v.replace("\\\\", "\\")`。
- 一旦原文本身包含**转义反斜杠紧跟 `n`/`r`/`t`/`"`**（如正则表达式 `\\n`、Windows 路径 `C:\\new\\test`），`v.replace("\\n", "\n")` 会把第一个反斜杠之后的 `\n` 误匹配为换行符。结果：
  - `\\n` 被破坏成 `\<真换行>`；
  - `C:\\new\\file` 被破坏成 `C:\<换行>ew\file`；
  - 最后一步 `v.replace("\\\\", "\\")` 根本匹配不到原本的双反斜杠。

### 3. 具体怎么改
- 用单遍正则扫描替代顺序 `.replace()`：

```python
_UNESCAPE_MAP = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    '"': '"',
    "\\": "\\",
}
_UNESCAPE_RE = re.compile(r'\\([nrt"\\])')
```

- 在 `for key in result:` 中改为：

```python
if isinstance(result[key], str):
    result[key] = _UNESCAPE_RE.sub(lambda m: _UNESCAPE_MAP[m.group(1)], result[key])
```

### 4. 改完什么效果 & 为什么要这么改
- 效果：`\\n` 只会匹配开头的 `\\` 并替换为单 `\`，紧随其后的 `n` 保留为普通字符；`\n` 则正确还原为真换行。
- 为什么用单遍 `re.sub`：顺序替换无法区分“已转义的反斜杠”和“下一组转义序列的前缀”，只有从左到右单遍消费已匹配 token 的扫描器才能保证无歧义。

### 5. 改完会不会有其他可能的影响
- **影响面**：仅影响标准 `json.loads` 与 `json5.loads` 均失败后落入策略 3 的极端容错路径。
- **边界情况**：未在 `_UNESCAPE_MAP` 中的转义（如 `\s`、`\d`、`\/`）保持原样不被破坏，与原逻辑一致（原逻辑也不处理这几项）。
- **验证**：补充单测覆盖 `\\n`、`C:\\new\\table`、`\\\"` 等混合转义串的解析结果。

---

## #2 `write_file` 原子写回编码对齐与 `.hermes-tmp` 清理

### 1. 改什么
- 目标：[tools/write_file.py](file:///d:/Engineering/dummy/tools/write_file.py#L353-L471)，必要时从 [tools/edit_file.py](file:///d:/Engineering/dummy/tools/edit_file.py#L45-L51) 抽取共享小 helper（`_cleanup_tmp`、`_detect_text_meta` 或复用读取逻辑）。

### 2. 不改会怎样
- **静默转码破坏**：`write_file` 读取已有文件时通过 `_read_existing()` 支持多编码（`utf-8`、`utf-8-sig`、`gbk` 等），但第 446 行原子写入仍写死 `open(tmp_path, "w", encoding="utf-8")`。对原有 GBK 文件执行 `append` 或 `line` 修改时，文件会被静默转码为 UTF-8，与 `edit_file`“保留原编码与原换行风格”的行为不一致，下游依赖 GBK 的脚本或工具会乱码。
- **临时文件残留**：第 445-448 行在写 `.hermes-tmp` 或 `os.replace` 期间若遇到 `PermissionError`、`OSError`（如磁盘满）或编码错误，不会清理已创建的 `*.hermes-tmp` 残留文件。
- **未捕获 `UnicodeEncodeError`**：一旦改为按原编码（如 `gbk`）写回，若写入内容含目标编码无法表示的字符（如 emoji），会抛出 `UnicodeEncodeError`（`ValueError` 子类，**不是** `OSError`），穿透 `except OSError` 导致未清理临时文件且绕过友好的错误提示。

### 3. 具体怎么改
1. **抽取/复用临时文件清理与读取元信息**：
   - 将 `_cleanup_tmp(tmp_path)` 抽到公共位置或两端共用；
   - 让 `write_file` 在读取已有文件时一并记录原文件的**编码 `_enc`** 与**换行风格 `_newline`**（注意以 `newline=""` 读取或从原始文本检测 `\r\n` / `\n`，避免 Python 通用换行把 CRLF 吞掉）。
2. **区分各 `mode` 的写回编码策略**：
   - **`append` / `line` 模式（已有文件）**：严格使用原文件的 `_enc` 和 `_newline` 写回（`open(tmp_path, "w", encoding=_enc, newline="")`），并在写入前按 `_newline` 还原换行符。
   - **`overwrite` 模式**：需要明确设计选择——
     - **方案 A（推荐）**：新建文件或显式覆盖场景中，若原文件存在且能用 `_enc` 编码，则沿用 `_enc`（或仅在 `append`/`line` 沿用 `_enc`，`overwrite` 仍保持 `utf-8` 并在返回消息中注明编码）。
     - **注意**：[tools/edit_file.py](file:///d:/Engineering/dummy/tools/edit_file.py#L226) 当前提示「可以改用 write_file 整份重写成 utf-8」。建议采用**`append`/`line` 严格沿用 `_enc`+`_newline`，`overwrite` 保持 `utf-8`**（既修掉非预期转码 bug，又保留了 `edit_file` 所说的“整份重写成 utf-8”退路，且不改变 `overwrite` 既有语义）。
     - **防静默转码提示**：当 `mode == "overwrite"` 且已有文件 `_enc not in ("utf-8", "utf-8-sig")` 时，在 `_show_diff` 预览前加一行明确提示：`⚠️ 这次写入会把文件从 {_enc} 转成 utf-8`（正好复用第 355 行已读取但未使用的 `_enc`），让用户在确认 `y` 前知情。
3. **补全异常处理与清理**：
   - 在写入 `.hermes-tmp` 与 `os.replace` 外层统一捕获 `(PermissionError, UnicodeEncodeError, OSError)`，在进入异常处理时先调用 `_cleanup_tmp(tmp_path)`，再返回结构化中文错误提示（含 `UnicodeEncodeError` 的编码提示）。

### 4. 改完什么效果 & 为什么要这么改
- 效果：GBK/CRLF 文件在 `append`/`line` 修改后保持原编码和原换行符；任何写盘失败都不会遗留 `.hermes-tmp` 垃圾文件；`UnicodeEncodeError` 给出清晰可执行提示而非堆栈穿透。
- 为什么要这么改：局部修改（`append`、`line`）的契约是“不改变未改动部分的格式与编码”，而整份覆盖（`overwrite`）保留 `utf-8` 可避免破坏已有工具间提示和新建/转码预期。

### 5. 改完会不会有其他可能的影响
- **影响面**：主要影响对非 UTF-8、CRLF 文件执行 `write_file(mode="append" | "line")` 的场景；新建文件与 `utf-8` 文件行为完全不变。
- **注意**：`write_file` 返回的 `[换行 ...]` 统计仍基于最终落盘文件检测，不受影响；需要确认现有 `test_write_file.py` 中对 `overwrite` 的断言无需修改或已对齐。

---

## #3 `_InterruptListener.pause()` 空等 0.5s 与退格边界越界

### 1. 改什么
- **3a**：[core.py](file:///d:/Engineering/dummy/core.py#L386-L402) 的 `_InterruptListener.pause()`。
- **3b**：[core.py](file:///d:/Engineering/dummy/core.py#L349-L354) 的 `_InterruptListener._poll_loop()` 退格键处理分支。

### 2. 不改会怎样
- **3a**：当设置了 `DUMMY_NO_INTERRUPT_LISTENER=1` 或在 Linux/macOS 下 `import msvcrt` 失败时，后台监听线程未启动，`_paused_seen` 永远不会被 `set()`。每次交互输入或确认调用 `pause(timeout=0.5)` 都会死等 0.5 秒超时才返回，无谓拖慢每次用户输入响应。
- **3b**：在 `_poll_loop` 中按退格键执行 `self._buffer = self._buffer[:-1]`。如果 `_buffer` 里已有之前回车提交但尚未被主循环消费的完整行（末尾是 `\n`），此时在空输入状态下按退格会删掉上一行的 `\n`，把两行拼成一行，导致 `take_line()` 拿不到完整行或指令被拼接破坏。

### 3. 具体怎么改
- **3a**：在 `pause()` 开头增加早退守卫：

```python
if self._msvcrt is None:
    return
```

- **3b**：把退格逻辑**抽成纯函数**，再限制它只删当前未提交行的最后一个字符：

```python
# 模块级（或 _InterruptListener 的 staticmethod），便于单测直接驱动
def _apply_backspace(buffer: str) -> str:
    """退格键：只删当前未提交行的最后一个字符，**不跨 \n**。"""
    last_nl = buffer.rfind(chr(10))
    if len(buffer) > last_nl + 1:
        return buffer[:-1]
    return buffer
```

`_poll_loop` 的退格分支改成：

```python
if ch in (chr(8), chr(127)):          # 退格/删除
    with self._lock:
        self._buffer = _apply_backspace(self._buffer)
    if typing:
        self._echo_raw("\b \b")
```

### 4. 改完什么效果 & 为什么要这么改
- 效果：无监听线程时 `pause()` 零延迟返回；退格键绝对不会跨越 `\n` 破坏缓冲区里已提交的整行输入。
- 为什么这么改：两处均为极低成本的防御性边界修正，直接消除隐蔽的延迟与状态损坏。

### 5. 改完会不会有其他可能的影响
- **影响面**：`self._msvcrt is None` 时本来就没有后台线程在读控制台，早退无任何副作用；退格守卫只影响“当前行已空但缓冲区还有历史行”的场景，正常打字退格行为不变。
- **验证**：单测 `DUMMY_NO_INTERRUPT_LISTENER=1` 下 `pause(0.5)` 耗时 `< 0.05s`；模拟 `_buffer = "/p\n"` 后按退格，验证 `/p\n` 保持完整。

---

## #4 `run_improvement()` 多文件修改失败时未回退前面已改文件

### 1. 改什么
- 目标：[core.py](file:///d:/Engineering/dummy/core.py#L2042-L2104) 中 `DummyAgent.run_improvement()` 的修改—验证—回退循环。

### 2. 不改会怎样
- 当前逻辑在 `for ch in proposal["changes"]:` 内逐个执行：备份 → 写入 → `verify_change(file_path)` → **通过就立刻 `os.remove(backup)`**。
- 当提案包含 ≥ 2 个文件时，若第 1 个文件修改后单文件验证通过并删掉了备份，而第 2 个文件验证失败触发回退，只会回退第 2 个文件；第 1 个文件会以“半成品”状态留在工作区，违背“失败自动回退”的原子性承诺。
- 若同一份提案的 `changes` 里意外对同一个文件列了两条改动，第二次循环直接 `shutil.copy(abs_path, backup)` 还会用改过一次的内容覆盖原始备份。

### 3. 具体怎么改
1. **前置校验与去重保护**：
   - 在真正动任何文件之前，先遍历检查 `proposal["changes"]` 中所有文件的 `_is_allowed_file()` 和 `os.path.isfile(abs_path)`（全部合法才开始备份与修改，避免改到一半才发现后面文件路径非法或不存在）。
   - 记录 `backups: dict[str, str] = {}`（`file_path -> backup_path`），同一 `file_path` 只在首次出现时创建 `.improve-bak`（不覆盖原始备份）。
2. **两阶段提交/验证或统一延迟清理**：
   - 对每个 `ch` 写入新内容后，跑 `verify_change(file_path)`（或全部写入后再统一跑对应文件门 + 全量 pytest）；
   - **任意一步异常或验证失败**：遍历 `reversed(list(backups.items()))` 对所有已备份文件执行 `rollback_file(fp, bak)`，记录教训与日志后返回；
   - **全部文件修改与验证都通过后**：再统一清理所有 `.improve-bak` 文件。
   - 使用 `try ... finally` 确保无论成功还是失败回退，已创建的 `.improve-bak` 都能清理干净（失败时先还原再删备份）。

### 4. 改完什么效果 & 为什么要这么改
- 效果：多文件自我改进具备事务原子性——要么全部通过验证生效，要么全部恢复到改进前状态，且不留孤立备份文件。
- 为什么这么改：`self_improve` 的核心安全设计是“改坏自动回退”，多文件局部成功实际上仍是损坏状态（跨文件接口可能不配套）。

### 5. 改完会不会有其他可能的影响
- **影响面**：仅影响 `run_improvement()`（`/improve <tool>` 手动命令）。
- **注意**：单文件提案的行为与返回值结构（`status`、`failures`、`changes` 等字段）保持完全兼容，不影响已有单测断言。
- **验证**：新增多文件提案测试——第 1 个文件合法可过，第 2 个文件故意制造语法/单测失败，验证第 1 个和第 2 个文件均被还原且无 `.improve-bak` 残留。

---

## #5 `session_store.py` 抽取统一 `_connect()` 上下文管理器并开启 WAL

### 1. 改什么
- 目标：[session_store.py](file:///d:/Engineering/dummy/session_store.py) 的 `_ensure_schema()` 与全文件 29 处 `sqlite3.connect(self.db_path)` 调用。

### 2. 不改会怎样
- **连接泄漏**：全文件 29 处各自 `sqlite3.connect(self.db_path)`，其中 7 个方法（`_ensure_schema`、`create_session`、`list_sessions`、`get_latest_session_id`、`load_history`、`get_archived_tool_result`、`list_memories`）没有 `try/finally: conn.close()`，查询或迁移抛异常时会泄漏 SQLite 连接句柄。
- **并发锁冲突风险**：当前默认 `journal_mode=delete`，且部分只读连接未设 `busy_timeout`。在多进程并发读写同一 `session.db`（例如两个终端窗口或后台索引/查询同时访问）时，读写互相阻塞更容易触发 `sqlite3.OperationalError: database is locked`。

### 3. 具体怎么改
1. **在 `SessionStore` 新增 `_connect()` 上下文管理器**：

```python
@contextmanager
def _connect(self, *, row_factory=None):
    conn = sqlite3.connect(self.db_path, timeout=10.0)
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        if row_factory is not None:
            conn.row_factory = row_factory
        yield conn
    finally:
        conn.close()
```

   - **关键注意点**：
     - `@contextmanager` 的 `with self._connect() as conn:` 退出时**只负责 `finally: conn.close()`，不会自动提交事务**；同时 Python `sqlite3` 原生 `with conn:` 也只管事务而不关连接。
     - **不要**在每次 `_connect()` 里执行 `PRAGMA journal_mode=WAL`。`journal_mode=WAL` 是持久化数据库级属性，在只读连接里重复执行会尝试拿写锁，高并发下反而更容易报 `database is locked`。
2. **仅在 `_ensure_schema()` 初始化时设置一次 WAL**：
   - 在 `_ensure_schema()` 内执行 `conn.execute("PRAGMA journal_mode=WAL")`（外加 `try/except sqlite3.OperationalError` 兜底只读挂载等极端环境）。
3. **统一替换全部 29 处连接**：
   - 7 处原本无 `try/finally` 的方法直接改用 `with self._connect(...) as conn:`；
   - 其余已有 `try/except/finally` 的写操作方法也统一改用 `with self._connect() as conn:`，**必须原样保留各自显式的 `BEGIN IMMEDIATE`、`conn.commit()`（19 处）和 `except Exception: conn.rollback(); raise`**，切勿误以为 `with self._connect()` 会自动提交而删掉 `commit()`。

### 4. 改完什么效果 & 为什么要这么改
- 效果：消除所有路径下的 SQLite 连接泄漏；所有连接统一具备 10s `busy_timeout`；开启 WAL 后支持读写并发，大幅降低多进程锁冲突概率；代码去重。
- 为什么这么改：集中连接工厂是后续所有持久化维护的基础，同时避免把数据库级 PRAGMA 误放进连接级热路径。

### 5. 改完会不会有其他可能的影响
- **副作用（WAL 文件）**：开启 WAL 后，同目录下会伴生 `session.db-wal` 与 `session.db-shm` 两个辅助文件（正常退出/checkpoint 后合并）。
  - 注意检查：如果有测试或外部脚本直接复制单个 `session.db` 做备份（未关闭连接或未 checkpoint），可能只拷走主库。现有测试多使用 `tmp_path` 或通过 `SessionStore` API 访问，影响极小；`retention.py` / `legacy_images.py` / `stale_locks.py` 仍有少量独立 `sqlite3.connect(store.db_path)`，本次保持不变或后续再统一，不影响功能。
- **验证**：跑全量 `tests/` 确认 FTS 搜索、会话锁、归档、记忆增删改查无锁冲突和资源警告。

---

## #6 `ToolRegistry._missing_required()` 精确放行空字符串 `""`

### 1. 改什么
- 目标：[tools/registry.py](file:///d:/Engineering/dummy/tools/registry.py#L346-L347) 的 `_missing_required()`。

### 2. 不改会怎样
- 当前判断为：
  `if p not in arguments or arguments[p] in (None, "")`
- 当模型合法调用 `write_file(path="pkg/__init__.py", content="")` 创建空文件时，`content=""` 被当作缺失参数拦下，返回 `[参数错误] write_file 缺少必填参数: content`，导致 Agent 无法创建空文件。

### 3. 具体怎么改
- **不能对所有参数一刀切放行 `""`**：如果对 `path=""`、`command=""`、`old_string=""` 也放行 `""`：
  - `terminal(command="")` 会真的启动一次无意义的 `bash -lc ""`；
  - `read_file(path="")` / `write_file(path="", content="...")` 会绕过友好的参数缺失提示，走到 `workspace.resolve("")` 变成 `IsADirectoryError`。
- **精确修法**：只对语义上允许空串的字段（目前即 `write_file` 的 `content`）仅判 `None`/缺失，其它必填字符串字段仍拦截 `""`：

```python
allow_empty = {"content"} if tool_name == "write_file" else set()
return [
    p for p in req
    if p not in arguments
    or arguments[p] is None
    or (p not in allow_empty and arguments[p] == "")
]
```

### 4. 改完什么效果 & 为什么要这么改
- 效果：`write_file(path="a.py", content="")` 可以正常创建空文件；同时 `path=""`、`command=""` 仍能被 `dispatch` 层的友好参数错误提示拦截，不退化。
- 为什么这么改：用“字段级白名单”精确表达语义差异，比全局放行 `""` 更安全、不会削弱现有参数校验质量。

### 5. 改完会不会有其他可能的影响
- **影响面**：仅当模型调用 `write_file` 且显式传 `content=""` 时放行进入 `write_file_handler`。
- **需核对**：`write_file_handler` 内部对 `content=""`（`overwrite` / `append` / `line`）是否都能正常处理：
  - `overwrite`：`"".count("\n") + 1` 为 1 行、0 字符，正常写空文件；
  - `append`：`old_content + ""` 无变化；
  - `line`：`"".splitlines(keepends=True)` 为 `[]`，若访问 `new_lines[-1]` 会报错（第 413-414 行：`if not new_lines or not new_lines[-1].endswith("\n"): new_lines[-1] = new_lines[-1] + "\n"` —— **顺带发现！如果 `mode="line"` 且 `content=""`，`new_lines` 为空列表 `[]`，`not new_lines` 为 True 后执行 `new_lines[-1]` 会报 `IndexError`!**）。
- **顺带处理**：在 `write_file.py` 第 413 行若 `not new_lines` 时应设 `new_lines = [""]`（或把 `""` 视为删除该行 `new_lines = []`），避免 `mode="line", content=""` 触发 `IndexError`。

---

## 实施顺序与验证方案

1. **推荐修改顺序**（由低风险到中风险逐项提交或分组验证）：
   1. 第 1 批（低风险）：#1（`core.py` 正则反转义） + #3a/3b（`core.py` `pause()` 与退格） + #6（`registry.py` 放行 `write_file` 空 `content`，顺手修 `write_file.py` line 模式空串 `IndexError`）
   2. 第 2 批（中风险）：#2（`write_file.py` 保留编码/换行 + 临时文件清理 + `UnicodeEncodeError`）
   3. 第 3 批（中风险）：#4（`core.py` `run_improvement` 多文件原子回退）
   4. 第 4 批（中风险）：#5（`session_store.py` `_connect()` + WAL）
2. **每批验证**：
   - 按下方「详细测试方案」为每条修复补全对应单元测试；
   - 运行 `python -m pytest tests/ --ignore=tests/manual -n 8 -q` 确认全量绿灯。

---

## 详细测试方案（遵循项目测试哲学）

本项目测试设计遵循五条核心原则（详见 [test-blind-spots.md](file:///d:/Engineering/dummy/docs/91-experiences/test-blind-spots.md) 与 [00-overview.md](file:///d:/Engineering/dummy/tests/methodology/00-overview.md)）：
1. **失败模式驱动**：每条用例对应具体的失败场景，不写“能跑通就行”的宽泛断言；
2. **测装配，不伪造前提**：走公开入口（如 `registry.dispatch`、`write_file_handler`、`run_improvement`），不靠手工改内部状态跳过前置逻辑；
3. **证伪优先（防越界）**：既测放行，也测不该放行的相邻输入仍被拦住；
4. **异常/清理路径同权**：编码异常、写盘异常、多步部分失败、连接异常都必须有断言；
5. **变异可证伪**：每条修复都明确“把关键修复行删掉/改回原样，哪条测试会红”。

---

### 测试方案 #1：`_parse_tool_arguments` 正则兜底反转义

- **目标测试文件**：`tests/test_arg_guard.py`（已有 `_parse_tool_arguments` 的 regex fallback 测试类，直接追加到该处最顺）
- **涵盖范围**：
  1. 混合转义还原（`\\n`、`\\t`、`\\r`、`\\"`、`\\\\` 与真换行 `\n` 并存）
  2. 未定义转义保留（如正则 `\d`、`\s`）
  3. 真实失败模式入口：构造含未转义双引号的畸形 JSON，强制绕过 `json.loads` 与 `json5.loads` 落入策略 3（`strategy == "regex"`）
- **测什么 & 怎么测**：
  - **用例 1（正则字面量 + Windows 路径）**：构造 `raw = '{"path": "a.py", "content": "re = "\\n\\n"; p = "C:\\new\\file""}'` —— **content 里含未转义的双引号**，`json.loads` 和 `json5.loads` 都会失败，**真落到策略 3（`strategy == "regex"`）**。断言返回 `(parsed, "regex")`，且 `parsed["content"] == 're = "\\n\\n"; p = "C:\\new\\file"'`（其中 `\n` 是**字面**反斜杠+n 两处，`C:\new\file` 是字面路径）。
    > ⚠️ **构造 `raw` 时务必让它进策略 3**：`json.loads` 能解出的 raw（如 content 里的 `\"` 是**合法** JSON 转义）会走策略 1，测不到 `re.sub`。自检：`json.loads(raw)` 抛 `JSONDecodeError` 且 `json5.loads(raw)` 也抛异常。
  - **用例 2（真换行与字面 `\n` 混排）**：同法构造含 `line1\n\\nline2`（真换行 + 字面 `\n`）的 raw，断言还原后为 `"line1\n\\nline2"`。同样要确保 raw 进策略 3。
  - **用例 3（未知转义不破坏）**：输入含 `\\d+\\s*`，断言保留 `\d+\s*`。
- **变异守门**：把 `re.sub` 改回原 `ESCAPE_MAP` 循环 → 用例 1 和用例 2 必红。

---

### 测试方案 #2：`write_file` 编码保留、换行保留与 `.hermes-tmp` 清理

- **目标测试文件**：`tests/test_write_file_encoding.py`、`tests/test_write_line_ending.py`（已有专门测试文件，直接追加）
- **涵盖范围**：
  1. `append` 模式写回 GBK / UTF-8-SIG + CRLF 文件
  2. `line` 模式写回 GBK + CRLF 文件
  3. `overwrite` 模式语义边界（保留为 UTF-8，确保不破坏 `edit_file` 提示的“整份重写成 utf-8”退路）
  4. `UnicodeEncodeError` 异常捕获、友好报错与 `.hermes-tmp` 清理
  5. `OSError` / `os.replace` 失败时 `.hermes-tmp` 清理
- **测什么 & 怎么测**：
  - **用例 1（GBK + CRLF 追加）**：用二进制预先写入 `b"\xd6\xd0\xce\xc4\r\n"`（GBK 编码的 `"中文\r\n"`），调用 `write_file_handler(path, "追加\n", mode="append")`（`_confirm=None`）。读取原始字节断言：能用 `gbk` 解码、不能当作 UTF-8 解码、且全文换行仍为 `\r\n`（不含孤立 `\n`）。
  - **用例 2（GBK + CRLF 行替换）**：预写两行 GBK + CRLF 文件，调用 `write_file_handler(path, "新二行", mode="line", line=2)`，读取原始字节断言仍为 `gbk` 编码且保持 `\r\n`。
  - **用例 3（`UnicodeEncodeError` 捕获与清理）**：对 GBK 文件调用 `write_file_handler(path, "🎉", mode="append")`。断言：① 返回错误字符串（包含编码提示，**不向外抛异常**）；② 原文件内容完好无损；③ `full_path + ".hermes-tmp"` 不存在。
  - **用例 4（`os.replace` 抛 `OSError` 清理）**：`monkeypatch.setattr(os, "replace", ...)` 抛 `OSError("disk full")`，调用 `write_file_handler`，断言返回 `[错误]` 文案，且 `.hermes-tmp` 已被删除。
  - **用例 5（`overwrite` 仍支持转成 UTF-8）**：对 GBK 文件执行 `mode="overwrite"` 写入 `"🎉"`，断言写入成功且落盘为 UTF-8（防回归）。
- **变异守门**：删掉 `_enc` 写回 → 用例 1/2 红；删掉 `except UnicodeEncodeError` 或 `_cleanup_tmp` → 用例 3/4 红。

---

### 测试方案 #3：`_InterruptListener.pause()` 与退格边界

- **目标测试文件**：`tests/test_interrupt_prefix.py` 或 `tests/test_input_layer.py`（或新增至现有的中断监听器测试文件中）
- **涵盖范围**：
  1. 无监听线程（`DUMMY_NO_INTERRUPT_LISTENER=1` 或 `_msvcrt=None`）时 `pause()` 的耗时
  2. 退格键在“有已提交历史行 + 当前行空”和“当前行有输入”两种状态下的行为
- **测什么 & 怎么测**：
  - **用例 1（3a：`pause()` 不空等）**：在 `monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")` 下实例化 `_InterruptListener()`，用 `time.monotonic()` 计时调用 `listener.pause(timeout=0.5)`，断言耗时 `< 0.1` 秒（远小于 0.5s）。
  - **用例 2（3b：退格不跨 `\n`）**：把退格逻辑**抽成纯函数** `_apply_backspace(buffer: str) -> str`（放到 `_InterruptListener` 模块级，或在类上做 `staticmethod`）—— `_poll_loop` 退格分支直接调它。先断言 `_apply_backspace("/p\n") == "/p\n"`（**不跨行**）；再以同一实例设 `listener._buffer = "/p\n"` 并调该函数，断言 `listener.take_line() == "/p"` 仍能取到完整行。
  - **用例 3（3b：当前行正常退格）**：`_apply_backspace("/p\nab") == "/p\na"`；连续两次后为 `"/p\n"`，第三次仍为 `"/p\n"`。
  - **为什么抽纯函数**：`_poll_loop` 依赖真 `msvcrt`（控制台），单测没法直接驱动它；若测试里「**模拟**退格逻辑」就等于在测试里重写一遍被测代码（违背本方案原则 2「测装配，不伪造前提」—— 抄一遍的逻辑改了，真实分支没改测试也不会红）。抽成纯函数后，`_poll_loop` 那一行改成调它，测的就是**产物**。
- **变异守门**：删掉 `if self._msvcrt is None: return` → 用例 1 耗时 ≥ 0.5s 必红；`_apply_backspace` 改回 `buffer[:-1]` → 用例 2 必红；`_poll_loop` 不调 `_apply_backspace` 而留着旧 `[:-1]` → 用例 2 也必红（因为不变量靠纯函数测，但分支没调它时是另一回事 —— 若要锁「分支确实调了她」，可在 `_poll_loop` 的退格分支留一条注释说明，或测试里 `monkeypatch` 替换 `_apply_backspace` 成 spy 后走一次退格）

---

### 测试方案 #4：`run_improvement()` 多文件修改原子回退

- **目标测试文件**：`tests/test_self_improve.py`（已有专门测试文件，直接追加）
- **涵盖范围**：
  1. 多文件提案中“第 1 个验证通过，第 2 个验证失败”的整批回退
  2. 同一提案重复出现同一 `file_path` 时的原始备份保护
  3. 验证全部通过后 `.improve-bak` 无残留
  4. 写入第 2 个文件时抛异常（如生成内容异常）的整批回退
- **测什么 & 怎么测**：
  - 使用 `tmp_path` 隔离真实仓库：注意 `core.py:124` 是 `from self_improve import (..., PROJECT_ROOT, ...)`（import 时绑定到 `core` 模块本地名），因此**必须同时 `monkeypatch` `core.PROJECT_ROOT` 与 `self_improve.PROJECT_ROOT`**（以及 `self_improve.IMPROVE_LOG`），仅 patch `self_improve.PROJECT_ROOT` 不会生效。在此基础上构造 `file_a.py`（内容 `"A0\n"`）与 `file_b.py`（内容 `"B0\n"`），并准备假 LLM + mock `verify_change`：
  - **用例 1（第 2 个文件门链失败 → 全回退）**：`generate_proposal` 返回修改 `[file_a.py, file_b.py]`；`verify_change` 对 `file_a.py` 返回 `[]`（通过），对 `file_b.py` 返回 `["pytest 门失败"]`；`_make_confirm` 返回 `"y"`。调用 `agent.run_improvement("terminal")` 后断言：
    - 返回 `status == "rolled_back"`；
    - `file_a.py` 内容**恢复为 `"A0\n"`**（关键：原代码会残留新内容！）；
    - `file_b.py` 内容恢复为 `"B0\n"`；
    - `file_a.py.improve-bak` 与 `file_b.py.improve-bak` 均不存在；
    - 记录了教训与 `self-improve.jsonl`。
  - **用例 2（同文件两次修改 + 第 2 次失败）**：提案 `changes` 含同一 `file_a.py` 两次，第 2 次验证失败，断言 `file_a.py` 恢复到最初 `"A0\n"` 而非第 1 次改完后的中间态。
  - **用例 3（多文件全过）**：`verify_change` 均返回 `[]`，断言两文件均更新且无任何 `.improve-bak` 残留。
- **变异守门**：在循环内单文件通过即 `os.remove(backup)` → 用例 1 中 `file_a.py` 无法回滚必红。

---

### 测试方案 #5：`session_store.py` 统一 `_connect()` 与 WAL 模式

- **目标测试文件**：`tests/test_persistence.py`（已有持久化测试文件，直接追加）
- **涵盖范围**：
  1. 库级 WAL 模式开启校验（且仅在初始化开启，不在只读查询重复切换）
  2. `_connect()` 异常路径的连接关闭与事务安全
  3. 静态/行为防回归：并发读写下不再轻易锁死、原有 7 个无 `try/finally` 方法在异常时关闭连接
- **测什么 & 怎么测**：
  - **用例 1（WAL 模式生效）**：在 `tmp_path / "s.db"` 初始化 `SessionStore`，用新连接查询 `PRAGMA journal_mode`，断言返回 `"wal"`。
  - **用例 2（异常必关连接）**：在 `with store._connect() as conn:` 内主动 `raise RuntimeError("boom")`，通过包装或追踪 `conn.close` 调用次数，断言异常外抛前 `close()` 已被调用 1 次。
  - **用例 3（AST 静态守卫，防后续回退）**：用 `ast` 扫描 `session_store.py`，断言全文件除 `_connect` 自身外，不再出现裸 `sqlite3.connect(` 调用（防止后续新增方法又绕过 `_connect()` 漏写 `finally`）。
  - **用例 4（并发读写基本连通）**：同一 `db_path` 建两个 `SessionStore` 实例，一个写消息、一个同时 `list_sessions()` / `load_history()` / `search()`，断言均不抛 `OperationalError: database is locked`。
- **变异守门**：删掉 `_ensure_schema` 中的 `PRAGMA journal_mode=WAL` → 用例 1 红；新增绕过 `_connect()` 的直连 → 用例 3 红。

---

### 测试方案 #6：`ToolRegistry._missing_required()` 精确放行空字符串

- **目标测试文件**：`tests/test_param_errors.py`（已有参数错误测试文件，直接追加）+ `tests/test_write_file_encoding.py`（覆盖 `write_file` 空串边界）
- **涵盖范围**：
  1. **正向**：`write_file(path="empty.py", content="")` 通过 `registry.dispatch()` 成功创建 0 字节（或空内容）文件
  2. **负向防越界**：`write_file(path="", content="abc")`、`read_file(path="")`、`terminal(command="")` 仍被 `dispatch()` 拦截并返回友好缺失参数提示
  3. **真实连带边界**：`write_file(path="x.txt", content="", mode="line", line=1)` 不再因 `new_lines == []` 触发 `IndexError`
- **测什么 & 怎么测**：
  - **用例 1（真实创建空文件）**：通过 `create_default_registry().dispatch("write_file", {"path": str(tmp_path / "__init__.py"), "content": ""})` 执行，断言文件确实存在且内容为 `""`，返回结果含 `"成功"`。
  - **用例 2（其他必填空串仍拦截）**：参数化测试 `("write_file", {"path": "", "content": "x"})`、`("read_file", {"path": ""})`、`("terminal", {"command": ""})`，断言 `dispatch()` 返回包含 `"缺少必填参数"` 的提示，且不触发底层 `IsADirectoryError` 或执行空命令。（注：`edit_file(old_string="")` 目前同样在 `_missing_required` 被拦截为“缺少必填参数”，`allow_empty` 仅放行 `write_file` 的 `content`，保持现状不变。）
  - **用例 3（`content=None` 仍拦截）**：`dispatch("write_file", {"path": "a.py", "content": None})` 仍返回 `"缺少必填参数: content"`。
  - **用例 4（`mode="line"` 传空串 `content=""`）**：对已有 2 行文件执行 `write_file_handler(path, "", mode="line", line=1)`，断言不抛 `IndexError` 并按预期完成替换。
- **变异守门**：把 `_missing_required` 改回一刀切 `in (None, "")` → 用例 1 红；改回一刀切全部放行 `""` → 用例 2 红。

---

## 执行与验证记录（2026-12-15）

- **实现文件**：`core.py`、`tools/write_file.py`、`tools/registry.py`、`session_store.py`、`self_improve.py`（`rollback_file()` 补充无 `git` 环境 `except OSError` 容错）。
- **新增测试文件/用例**：`tests/test_arg_guard.py`、`tests/test_interrupt_prefix.py`（含 `test_poll_loop_backspace_uses_apply_backspace_guard`）、`tests/test_param_errors.py`、`tests/test_write_file_encoding.py`、`tests/test_self_improve.py`、`tests/test_persistence.py`（含 `test_session_store_no_bare_sqlite3_connect` 与 `test_connect_sets_busy_timeout`）。
- **最终全量验证**：`python -m pytest tests/ --ignore=tests/manual -n 8 -q` → **`1243 passed, 1 xfailed, 3 warnings in 42.33s`**。

