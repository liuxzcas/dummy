"""
tools/write_file.py — write_file 工具实现

写入内容到指定文件，自动创建父目录。

=== 路径安全 ===

项目根目录内：无限制自动写入。
项目根目录外：需要用户手动确认，防止 Agent 误操作写到系统关键路径。

=== Diff 预览（覆盖已有文件时） ===

覆盖已有文件时，自动对比新旧内容并展示差异供用户确认。
这是防止误覆盖的关键安全环节。

=== 确认机制（2026-08-14 定稿） ===

所有修改已有文件的动作（overwrite / line / append / 路径外）都要确认。
确认交互在 handler 内（diff/行级预览），输入收集与 '/p' 拦截由
core 注入的 _confirm 函数统一处理。_confirm 为 None 时跳过确认。
确认前置、零副作用：所有有副作用的操作严格排在确认之后，
打断（InterruptSignal）发生时没有需要回滚的状态。

=== 原子写入 ===

先写入 .tmp 文件再 rename 到目标路径。
如果写入中途进程崩溃，不会留下半截文件。
"""

import os
import difflib
import py_compile

from colors import paint, YELLOW, NEUTRAL, RED, GREEN
from ui import ui
import workspace
import turn_context
from .edit_file import _cleanup_tmp
from .registry import FileReceipt, check_before_action, file_version


# ===========================================================
# 写计划(plan=True)—— 2026-12-02 用户定
# ===========================================================
# 目标:让模型只管"写什么内容",路径/文件名/隔离全部由代码决定。
# 详见 write_file_handler 文档里 plan 参数的说明。

# 计划必须有的三段。缺了不拒绝写入,只在返回里说清楚 ——
# 直接拒绝会让模型反复重试(arg_guard 那次的教训)。
_PLAN_SECTIONS = ("## 目标", "## 读到的", "## 推断", "## 步骤")


def _looks_like_plan(path: str | None) -> bool:
    """文件名是 _plan.md 就当计划 —— 模型忘传 plan=True 时的保险丝。"""
    if not path:
        return False
    return os.path.basename(os.path.normpath(str(path))).lower() == "_plan.md"


def write_target(path, plan=False):
    """Shared by dispatch reservation and the actual write, including plan redirection."""
    if plan or _looks_like_plan(path):
        return turn_context.plan_path(workspace._plan_session_id())
    return workspace.resolve(path)


def _write_plan(path: str | None, content: str, _confirm=None) -> str:
    """写本会话的计划。路径由 turn_context 决定,不接受模型指定。

    ============ 为什么忽略 path 的目录部分 ============
    模型可能想放在自己建的工作目录下(实测写了 cw/_plan.md)。但计划是
    **元数据**,不是交付物 —— 放在哪里对模型没有任何用处,只会让
    "读计划"多一条要猜的路径。所以统一落在 garage 根下的会话专属文件。

    _confirm:计划写在 garage 内,不需要路径外确认,这个参数只为签名一致。
    """
    target = write_target(path, plan=True)
    text = content or ""

    try:
        check_before_action()
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as e:
        return f"[错误] 计划写入失败: {type(e).__name__}: {e}"

    # 统计:让模型看到"写进去了什么",不用自己再读一遍
    premises = turn_context.parse_plan_premises(text)
    read_n = len([p for p in premises if p.startswith("[读到]")])
    infer_n = len([p for p in premises if p.startswith("[推断]")])
    steps = turn_context.parse_plan_steps(text)

    missing = [s for s in _PLAN_SECTIONS if s not in text]
    head = (f"已写入计划: {os.path.basename(target)}"
            f"({read_n} 条读到的、{infer_n} 条推断、{len(steps)} 个步骤)")
    if missing:
        return (f"{head}\n[提示] 计划里缺少 {' / '.join(missing)} 段 —— "
                "格式不完整时,收尾的「计划对照」和开工前的推断提示都会失效。"
                "建议按 ## 目标 / ## 读到的 / ## 推断 / ## 步骤 重写。")
    return head


# ---- 文件类型验证器注册表 ----
# 扩展方法：加一个验证函数，注册到这里即可
# 签名：validator(path: str) -> (ok: bool, message: str)
VERIFIERS: dict[str, callable] = {}


def _verify_python(path: str) -> tuple[bool, str]:
    """Python 语法检查：使用 py_compile 编译文件。"""
    try:
        py_compile.compile(path, doraise=True)
        return (True, "")
    except py_compile.PyCompileError as e:
        # 提取行号和错误信息
        msg = str(e)
        line_num = ""
        if hasattr(e, "lineno") and e.lineno:
            line_num = str(e.lineno)
        elif "line " in msg:
            import re
            m = re.search(r"line (\d+)", msg)
            if m:
                line_num = m.group(1)
        return (False, f"第{line_num}行: {msg}" if line_num else msg)


VERIFIERS[".py"] = _verify_python
# ---- 后续扩展 ----
# VERIFIERS[".html"] = _verify_html   # Phase 2+
# VERIFIERS[".json"] = _verify_json   # Phase 2+


def _colorize_diff_line(line: str) -> str:
    """diff 行着色:旧内容(-)红、新内容(+)绿,其余默认。

    ---/+++(文件头)与 @@(hunk 头)保持默认色;DUMMY_COLOR=0 时
    paint 原样返回,不影响测试与无色彩终端。
    """
    stripped = line.rstrip()
    if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
        return stripped
    if line.startswith("+"):
        return paint(stripped, GREEN)
    if line.startswith("-"):
        return paint(stripped, RED)
    return stripped


def _read_existing(full_path: str) -> tuple[str | None, str]:
    """读一个已存在的文件,返回 (文本, 编码名);读不了返回 (None, 错误说明)。

    ============ 为什么需要它(2026-12-15) ============
    原来 write_file 的三个 mode 各自 `open(..., "r", encoding="utf-8")`,
    且整个 handler 只 catch 了 (PermissionError, IsADirectoryError, OSError)。
    **UnicodeDecodeError 是 ValueError 的子类,不是 OSError** —— 漏掉 →
    穿透到 ToolRegistry.dispatch → "[ToolDispatch] write_file 执行异常:
    UnicodeDecodeError: ..."。模型看不到可操作的提示。

    GBK 文件在中文 Windows 上很常见(如 .bat / 老的 .txt / .reg)。

    复用 read_file 的 `_try_decode`(BOM / UTF-16 BOM / GBK 三对都处理过)。
    **解码不干净**(有 U+FFFD 的 "utf-8(有解码错误)")→ 返回 None ——
    那种内容不能写回,否则会把坏内容固化进文件。
    """
    from .read_file import _try_decode
    try:
        with open(full_path, "rb") as f:
            raw = f.read()
    except (PermissionError, OSError) as e:
        return None, f"{type(e).__name__}: {e}"
    text, enc, bad = _try_decode(raw)
    if "(" in enc:          # "utf-8(有解码错误)"
        return None, (f"不是可安全解码的文本文件(utf-8/gbk 都解不干净,"
                      f"有 {bad} 处替换字符)")
    return text, enc


def _show_diff(old: str, new: str, path: str, _confirm, *, creating=False) -> bool:
    """展示新旧内容差异，询问用户是否确认。返回 True 表示确认写入。

    输入收集由 core 注入的 _confirm 处理(命中 /p 抛 InterruptSignal，
    不返回)；handler 只负责 y/n/d 语义判断。
    """
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)

    if old_lines == new_lines and not creating:
        ui.raw(f"  文件内容无变化，跳过写入: {path}")
        return False

    diff = list(difflib.unified_diff(
        old_lines, new_lines,
        fromfile="旧", tofile="新",
        n=2,  # 每个差异块上下各 2 行上下文
    ))

    # 展示 diff（截断显示，太长的话只显示头尾）
    MAX_DIFF_LINES = 40
    if len(diff) > MAX_DIFF_LINES:
        for line in diff[:MAX_DIFF_LINES // 2]:
            ui.raw(f"  {_colorize_diff_line(line)}")
        ui.raw(f"  ... (省略 {len(diff) - MAX_DIFF_LINES} 行)")
        for line in diff[-MAX_DIFF_LINES // 2:]:
            ui.raw(f"  {_colorize_diff_line(line)}")
    else:
        for line in diff:
            ui.raw(f"  {_colorize_diff_line(line)}")

    # 统计变更量
    added = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
    label = '📝 write_file 将新建' if creating else '📝 write_file 将覆盖'
    ui.raw(f"\n{paint(label, NEUTRAL)}: {path}")
    ui.raw(f"  旧: {len(old_lines)} 行 → 新: {len(new_lines)} 行 (+{added}/-{removed})")
    ui.raw()
    choice = ""
    while choice not in ("y", "n", "d"):
        choice = _confirm("  输入 y 确认写入 / n 拒绝 / d 查看完整 diff: ").strip().lower()
    if choice == "d":
        # 显示完整 diff（通过分页）
        for line in diff:
            ui.raw(f"  {_colorize_diff_line(line)}")
        ui.raw()
        while choice not in ("y", "n"):
            choice = _confirm("  输入 y 确认写入 / n 拒绝: ").strip().lower()

    return choice == "y"


def _detect_line_ending(path: str) -> str:
    """读文件头判断**实际**写出的换行符,用于回报给模型。

    ============ 为什么要这个(2026-09-17 实测) ============
    Python 的 open(..., "w") 在 Windows 上会把 \n 转成 \r\n(平台换行转换),
    所以 dummy 写 .bat 时**本来就是 CRLF** —— 但模型不知道这件事。

    实测(conversation_20260917_175951):模型写完 .bat 后,又额外跑了一次
        sed -i 's/\r$//; s/$/\r/'
    去"修"换行符 —— 那一次调用**完全是多余的**(转换后还是 CRLF)。

    根因不是能力缺失(它已经写对了),是**信息缺失**:模型看不到写出来的
    是什么换行,只能假设"可能是 LF",于是去修。

    ============ 为什么"读"而不是"假设" ============
    可以按"Windows 上 Python 会转 CRLF"直接返回 "[CRLF]",但那是**假设**
    —— 一旦 newline 参数、Python 版本或调用方式变化,报告就成了假话。
    **读文件头拿到的才是事实**,和本项目"报告事实不报告假设"的原则一致。
    成本:读一次文件头(几毫秒)。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
    except OSError:
        return "?"
    # 区分"纯 CRLF / 纯 LF / 混合" —— 混合是需要模型知道的信息
    # (line 模式改单行时,新内容若是 LF 而原文件是 CRLF,就会混)
    CRLF = b"\r" + b"\n"
    crlf = head.count(CRLF)
    lf_only = head.replace(CRLF, b"").count(b"\n")
    if crlf and lf_only:
        return f"混合(CRLF×{crlf}, LF×{lf_only})"
    if crlf:
        return "CRLF"
    if lf_only:
        return "LF"
    return "无换行"


def write_file_handler(path: str, content: str, mode: str = "overwrite", verify: bool = True, line: int | None = None, line_end: int | None = None, plan: bool = False, _confirm=None) -> str:
    """写入内容到文件。自动创建父目录，路径安全受控。

    参数：
    - path: 文件路径
    - content: 要写入的内容
    - mode: "overwrite" — 覆盖写入（默认）；"append" — 追加到文件末尾；
            "line" — 替换指定行或行范围的内容（需传 line，可选 line_end）
    - verify: 是否验证文件内容。对 .py 文件自动做语法检查。
              分多次写入时，最后一次设 True，之前设 False。
    - line: 仅 mode="line" 时有效。指定要替换的起始行号（从 1 开始）。
    - line_end: 仅 mode="line" 时有效。指定要替换的结束行号（含两端，默认等于 line）。
    - plan: **写计划专用模式**(2026-12-02 用户定)。见下方说明。
    - _confirm: core 注入的确认函数(diff/行级/路径外确认用);None 时跳过确认

    ============ plan=True:把"写计划"从自由创作变成协议动作 ============
    用户原话:"我们让模型写计划或者读计划,规矩是比较清晰和固定的,
    所以我们的目标是尽可能不要让模型自己发挥出计划内容本身以外的事情。"

    计划这件事原本有三个自由度都交给模型:放哪、叫什么、什么格式。
    三个都是隐式约定,任一条被打破机制就静默失效 —— 实测
    (logs/conversation_20261202_211215.json #80)它写了 cw/_plan.md,
    而重定向只认恰好 "_plan.md",于是计划没隔离、检查点也没读到。

    plan=True 收掉前两个自由度:
      · 落在哪个文件 → 工具内部决定(garage 下 _plan_<会话id前8位>.md)
      · 文件名 → 固定
    只给模型留第三个:写什么内容。格式缺段时**写入照常成功**,
    但返回里明说缺哪段 —— 直接拒绝会引发反复重试(arg_guard 的教训)。

    文件名保险丝:path 的文件名是 _plan.md 时,即使没传 plan=True 也按
    plan 处理。模型忘传参数不会导致机制失效。
    """
    # ============ 计划模式:路径与文件名由这里裁决(2026-12-02) ============
    if plan or _looks_like_plan(path):
        return _write_plan(path, content, _confirm=_confirm)

    # ============ 相对路径落点改成 garage(2026-11-02 用户定) ============
    # 原来 `os.path.abspath(path)` 让相对路径跟着进程 cwd 走 ——
    # 但 dummy 可能从任意目录启动,模型写的 "foo.py" 会落到意想不到的地方。
    # 现在:相对路径 → garage/,绝对路径 → 原样(尊重模型的显式指定)。
    full_path = write_target(path)

    # ============ 项目根不由 cwd 决定(2026-12-12 修) ============
    # 原实现:
    #     project_root = os.path.abspath(os.getcwd())
    #     in_project   = full_path.startswith(project_root)
    #
    # 两个问题,都已实测:
    #
    # ① 根跟着启动目录走 —— 从 D:\ 启动时整个 D 盘都算"项目内",
    #    从别的目录启动时真项目文件反而算"项目外"。
    #
    # ② startswith 是纯字符串前缀 —— D:\Engineering\dummy_old\x.txt
    #    会被判成 D:\Engineering\dummy 的子路径。实测 7 条路径 5 条误判:
    #        dummy_old / dummy2 / dummy-backup / dummyX 全部误判为项目内
    #    后果是**跳过确认直接写**,新建文件时连 diff 确认都没有。
    #    这不是构造场景 —— 本机工作区旁边就有 dummy.worktrees。
    #
    # 现在: 根由 workspace.PROJECT_ROOT(模块自身位置)给出,不该随安装路径变化;
    #       归属判定走 workspace.is_inside_project()(补分隔符比较)。
    project_root = workspace.PROJECT_ROOT
    in_garage = workspace.is_inside_garage(full_path)
    in_project = workspace.is_inside_project(full_path)
    if not in_garage and not in_project:
        ui.raw(f"   项目: {project_root}")
        ui.raw(f"{paint('⚠️ write_file 试图写到项目目录之外', YELLOW)}:")
        ui.raw(f"   目标: {full_path}")
        choice = 0
        if _confirm is not None:
            while choice not in ("y", "n"):
                choice = _confirm("  输入 y 确认写入 / n 拒绝: ").strip().lower()
        if choice != "y":
            return f"[用户拒绝将内容写到项目目录之外] 写入已取消: {path}"
        ui.raw()  # 空行，让后续输出不挤在一起

    # ---- 写入 ----
    tmp_path: str | None = None
    write_enc = "utf-8"
    write_newline = None  # overwrite/新建沿用平台默认换行; append/line 保留原文件换行
    try:
        # 校验 mode
        if mode == "overwrite":
            action = "写入"
        elif mode == "append":
            action = "追加"
        elif mode == "line":
            action = "修改行"
        else:
            return f"[错误] 不支持的 mode 参数: {mode}（可选: overwrite, append, line）"

        if mode in ("overwrite", "append") and not os.path.exists(full_path) and _confirm is not None:
            if not _show_diff("", content, path, _confirm, creating=True):
                return "[用户拒绝] 新建文件已取消"

        # ---- Diff 预览（覆盖已有文件时；确认输入由 _confirm 收集） ----
        if mode == "overwrite" and os.path.exists(full_path):
            old_content, _enc = _read_existing(full_path)
            if old_content is None:
                return f"[错误] 读取失败: {_enc}"
            if _enc not in ("utf-8", "utf-8-sig"):
                ui.raw(f"  {paint(f'⚠️ 这次写入会把文件从 {_enc} 转成 utf-8', YELLOW)}")
            if old_content == content:
                return "[跳过] 文件内容无变化"
            if _confirm is not None and not _show_diff(old_content, content, path, _confirm):
                return "[用户拒绝] 覆盖已取消"

        # ---- 追加模式：合并原内容 ----
        if mode == "append" and os.path.exists(full_path):
            old_content, _enc = _read_existing(full_path)
            if old_content is None:
                return f"[错误] 读取失败: {_enc}"
            # 追加确认(零副作用:确认通过才合并;非 y/n 输入重新等待)
            if _confirm is not None:
                ui.raw(f"  {paint('write_file 追加模式', NEUTRAL)}: 将追加 {len(content)} 字符到 {path}")
                for nl in content.splitlines():
                    ui.raw(f"  {_colorize_diff_line(f'+ {nl}')}")
                choice = ""
                while choice not in ("y", "n"):
                    choice = _confirm("  输入 y 确认追加 / n 拒绝: ").strip().lower()
                if choice != "y":
                    return "[用户拒绝] 追加已取消"
            _newline = "\r\n" if "\r\n" in old_content else "\n"
            write_enc = _enc
            write_newline = ""
            appended = (content.replace("\r\n", "\n").replace("\n", _newline)
                        if _newline != "\n" else content)
            content = old_content + appended

        # ---- 行替换模式：替换指定行或行范围 ----
        if mode == "line":
            if line is None:
                return ("[参数错误] mode='line' 时必须指定 line(从 1 开始的行号)。\n"
                        "  若要覆盖整个文件,用 mode='overwrite'(或不传 mode)。")
            if not os.path.exists(full_path):
                return f"[错误] 文件不存在，无法修改行: {path}"
            _old_text, _enc = _read_existing(full_path)
            if _old_text is None:
                return f"[错误] 读取失败: {_enc}"
            _newline = "\r\n" if "\r\n" in _old_text else "\n"
            write_enc = _enc
            write_newline = ""
            old_lines = _old_text.splitlines(keepends=True)
            # ============ 为什么单独提示 line<1(2026-10-30 实测) ============
            # 742 次调用统计里,"行号越界: 起始行 0" 出现 16 次 ——
            # 模型传了 0,说明它按 0-based 思维填的。
            # 单纯报"越界"没告诉它原因,实测同一会话里会连犯两次
            # (第 86/92 条)。
            if line < 1:
                return (f"[参数错误] line 从 1 开始计数,收到 {line}。\n"
                        f"  该文件共 {len(old_lines)} 行,"
                        f"第 1 行 = 文件第一行。\n"
                        f"  若要覆盖整个文件,用 mode='overwrite';"
                        f"若要追加,跳过 line 参数即可。")
            if line > len(old_lines):
                return (f"[参数错误] line={line} 超出范围 —— 该文件共 "
                        f"{len(old_lines)} 行(行号 1~{len(old_lines)})。")
            end = line_end if line_end is not None else line
            if end < line or end > len(old_lines):
                return (f"[参数错误] line_end={end} 超出范围 —— 该文件共 "
                        f"{len(old_lines)} 行,且必须 >= line({line})。")
            old_content = "".join(old_lines)
            # 将新内容按行分割(content="" 时 new_lines 为空列表,不触发 IndexError)
            new_lines = content.splitlines(keepends=True)
            if new_lines and not new_lines[-1].endswith(("\n", "\r")):
                new_lines[-1] = new_lines[-1] + _newline
            if _newline != "\n":
                new_lines = [nl.replace("\r\n", "\n").replace("\n", _newline)
                             for nl in new_lines]
            old_range = old_lines[line - 1:end]
            old_text = "".join(old_range)
            new_text = "".join(new_lines)
            # ---- 行级确认（替换前，零副作用；非 y/n 输入重新等待） ----
            if _confirm is not None:
                ui.raw(f"  {paint('write_file line 模式', NEUTRAL)}: 修改第{line}~{end}行 ({len(old_range)}行 → {len(new_lines)}行)")
                for ol in old_range:
                    ui.raw(f"  {_colorize_diff_line(f'- {ol.rstrip()}')}")
                for nl in new_lines:
                    ui.raw(f"  {_colorize_diff_line(f'+ {nl.rstrip()}')}")
                choice = ""
                while choice not in ("y", "n"):
                    choice = _confirm("  输入 y 确认修改 / n 拒绝: ").strip().lower()
                if choice != "y":
                    return "[用户拒绝] 行修改已取消"
            # 替换范围
            old_lines[line - 1:end] = new_lines
            content = "".join(old_lines)
            # 展示修改的差异
            ui.raw(f"  write_file line 模式: 修改第{line}~{end}行 ({len(old_range)}行 → {len(new_lines)}行)")
            for ol, nl in zip(old_range, new_lines):
                if ol != nl:
                    ui.raw(f"  {_colorize_diff_line(f'- {ol.rstrip()}')}")
                    ui.raw(f"  {_colorize_diff_line(f'+ {nl.rstrip()}')}")
                    break
            if len(old_range) != len(new_lines):
                ui.raw(f"  (共替换 {len(old_range)} 行 → {len(new_lines)} 行)")

        # 最后一次检查之后，创建目录和原子写入作为同一次已接受操作收尾。
        check_before_action()
        parent = os.path.dirname(full_path)
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)

        # ---- 原子写入 ----
        # 先写临时文件，再 rename，确保不会留下半截文件
        tmp_path = full_path + ".hermes-tmp"
        with open(tmp_path, "w", encoding=write_enc, newline=write_newline) as f:
            f.write(content)
        existed = os.path.lexists(full_path)
        version = file_version(tmp_path) if workspace.active_task_id() else None
        os.replace(tmp_path, full_path)

        # 统计
        lines = len(content.splitlines())
        chars = len(content)
        result = (f"{action}成功: {path} ({lines} 行, {chars} 字符)"
                  f" [换行 {_detect_line_ending(full_path)}]")

        verification = None
        # ---- 文件验证（仅 verify=True 且有对应验证器时） ----
        if verify:
            ext = os.path.splitext(full_path)[1].lower()
            verifier = VERIFIERS.get(ext)
            if verifier is not None:
                v_ok, v_msg = verifier(full_path)
                verification = "语法检查通过" if v_ok else "语法检查失败"
                if not v_ok:
                    result += f"\n⚠️  语法检查未通过:\n{v_msg}"
        return FileReceipt(result, full_path, existed, verification, version)

    except PermissionError:
        if tmp_path:
            _cleanup_tmp(tmp_path)
        return f"[错误] 无权限写入: {path}"
    except IsADirectoryError:
        if tmp_path:
            _cleanup_tmp(tmp_path)
        return f"[错误] 路径是一个目录: {path}"
    except UnicodeEncodeError as e:
        if tmp_path:
            _cleanup_tmp(tmp_path)
        return (f"[错误] 写不进 {write_enc} 编码: {path}\n"
                f"  内容里有 {write_enc} 表示不了的字符({e.reason})。\n"
                f"  (可以改用 mode='overwrite' 整份重写成 utf-8, 或替换该字符)")
    except OSError as e:
        if tmp_path:
            _cleanup_tmp(tmp_path)
        return f"[错误] 写入失败: {type(e).__name__}: {e}"
