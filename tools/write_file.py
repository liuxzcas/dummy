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
import re
import py_compile
import stat
import uuid

from colors import paint, YELLOW, NEUTRAL, RED, GREEN
from ui import ui
import workspace
from .plan import plan_handler, plan_target
from .registry import FileReceipt, check_before_action, file_version


def _cleanup_tmp(tmp_path: str) -> None:
    """删掉写失败时可能留下的 .hermes-tmp 残留(2026-12-15)。"""
    try:
        os.remove(tmp_path)
    except OSError:
        pass      # 不存在 / 删不掉 都不用管


def _looks_like_plan(path: str | None) -> bool:
    """保留旧计划文件名的重定向。"""
    if not path:
        return False
    return os.path.basename(os.path.normpath(str(path))).lower() == "_plan.md"


def write_target(path):
    return plan_target() if _looks_like_plan(path) else workspace.resolve(path)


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
    if enc == "utf-16":
        # _try_decode 已消费 BOM。保留原字节序，避免写回时使用本机端序。
        enc = "utf-16-be" if raw.startswith(b"\xfe\xff") else "utf-16-le"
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


def _format_lines(text: str, existing: str = "") -> str:
    """按已有首个换行或宿主系统默认值处理新内容，不触碰保留段。"""
    first = existing.find("\n")
    ending = os.linesep if first < 0 else ("\r\n" if first > 0 and existing[first - 1] == "\r" else "\n")
    return text.replace("\r\n", "\n").replace("\n", ending)


def _detect_line_ending(path: str) -> str:
    """按写回文件头报告实际换行，UTF-16 按码元识别。"""
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
    except OSError:
        return "?"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        # 文件头可能恰好截断代理对，不影响换行识别。
        head = head.decode("utf-16", errors="replace").encode("utf-8")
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


def write_file_handler(path: str, content: str, mode: str = "overwrite", verify: bool = True, line: int | None = None, line_end: int | None = None, old_string: str | None = None, _confirm=None) -> str:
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
    - old_string: replace 模式唯一匹配的原文，content 为空表示删除。
    """
    if mode == "replace":
        if not isinstance(old_string, str) or not old_string:
            return "[参数错误] old_string 不能为空。"
        if line is not None or line_end is not None:
            return "[参数错误] replace 不能同时指定行号。"
    elif old_string is not None:
        return "[参数错误] old_string 仅用于 mode='replace'，未执行写入。"
    if not isinstance(content, str):
        return "[参数错误] content 必须是字符串。"
    if _looks_like_plan(path):
        if mode != "overwrite":
            return "[参数错误] _plan.md 为计划保留，请用 plan(action='write', content=...)。"
        return plan_handler("write", content, _confirm=_confirm)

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
    try:
        # 校验 mode
        if mode == "overwrite":
            action = "写入"
        elif mode == "append":
            action = "追加"
        elif mode == "replace":
            action = "修改"
        elif mode == "line":
            action = "修改行"
        else:
            return f"[错误] 不支持的 mode 参数: {mode}（可选: overwrite, append, line, replace）"

        exists = os.path.exists(full_path)
        if mode in ("overwrite", "append") and not exists:
            content = _format_lines(content)
            if _confirm is not None and not _show_diff("", content, path, _confirm, creating=True):
                return "[用户拒绝] 新建文件已取消"

        # ---- Diff 预览（覆盖已有文件时；确认输入由 _confirm 收集） ----
        if mode == "overwrite" and exists:
            old_content, _enc = _read_existing(full_path)
            if old_content is None:
                return f"[错误] 读取失败: {_enc}"
            content = _format_lines(content, old_content)
            if _enc not in ("utf-8", "utf-8-sig"):
                ui.raw(f"  {paint(f'⚠️ 这次写入会把文件从 {_enc} 转成 utf-8', YELLOW)}")
            if old_content == content:
                return "[跳过] 文件内容无变化"
            if _confirm is not None and not _show_diff(old_content, content, path, _confirm):
                return "[用户拒绝] 覆盖已取消"

        if mode == "replace":
            if not exists:
                return f"[错误] 文件不存在: {path}"
            if os.path.isdir(full_path):
                return f"[错误] 路径是一个目录: {path}"
            old, write_enc = _read_existing(full_path)
            if old is None:
                return f"[错误] 读取失败: {write_enc}"
            # 模型看到的是逻辑行，允许 LF/CRLF；定位仍使用原串下标，不改写匹配外的字节。
            needle = old_string.replace("\r\n", "\n")
            pattern = r"\r?\n".join(re.escape(part) for part in needle.split("\n"))
            if needle.startswith("\n"):
                pattern = r"(?<!\r)" + pattern  # CRLF 的 LF 不能重复算作第二处
            matches = re.finditer("(?=(" + pattern + "))", old)
            first = next(matches, None)
            if first is None:
                return "[未找到] old_string 出现 0 次，请用 read_file 核对原文。"
            start, end = first.span(1)
            count = 1
            lines = [str(old.count("\n", 0, start) + 1)]
            for count, match in enumerate(matches, 2):
                if count <= 10:
                    lines.append(str(old.count("\n", 0, match.start()) + 1))
            if count > 1:
                return (f"[不唯一] old_string 出现了 {count} 次（第 {', '.join(lines)} 行）。"
                        "请补充上下文使原文唯一。")
            replacement = _format_lines(content, old)
            if content == old_string or replacement == old[start:end]:
                return "[跳过] 文件内容无变化"
            content = old[:start] + replacement + old[end:]
            if _confirm is not None and not _show_diff(old, content, path, _confirm):
                return "[用户拒绝] 修改已取消"

        # ---- 追加模式：合并原内容 ----
        if mode == "append" and exists:
            old_content, _enc = _read_existing(full_path)
            if old_content is None:
                return f"[错误] 读取失败: {_enc}"
            content = _format_lines(content, old_content)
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
            write_enc = _enc
            content = old_content + content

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
            write_enc = _enc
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
            old_range = old_lines[line - 1:end]
            # 非末行需要分隔符；文件末尾没有换行时不擅自添加。
            if content and not content.endswith(("\n", "\r")) and (
                end < len(old_lines) or old_range[-1].endswith(("\n", "\r"))
            ):
                content += "\n"
            new_lines = _format_lines(content, _old_text).splitlines(keepends=True)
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
        # 同目录独占临时文件，避免固定后缀碰撞。POSIX 替换保留普通 rwx 位。
        permissions = None
        if os.name == "posix" and exists:
            info = os.lstat(full_path)
            if stat.S_ISREG(info.st_mode):
                permissions = info.st_mode & 0o777
        candidate = os.path.join(parent, uuid.uuid4().hex + ".hermes-tmp")

        def create_temp(name, flags):
            # 新文件沿用系统 umask，替换私有文件时不扩大临时文件可见范围。
            return os.open(name, flags, 0o600 if permissions is not None else 0o666)

        with open(candidate, "x", encoding=write_enc, newline="", opener=create_temp) as f:
            tmp_path = f.name
            if write_enc in ("utf-16-be", "utf-16-le"):
                f.write("\ufeff")  # 显式端序的编码器不会自动写 BOM
            f.write(content)
            if permissions is not None:
                f.flush()
                os.fchmod(f.fileno(), permissions)
        existed = os.path.lexists(full_path)
        version = file_version(tmp_path) if workspace.active_task_id() else None
        os.replace(tmp_path, full_path)

        # 统计
        lines = len(content.splitlines())
        chars = len(content)
        result = (f"{action}成功: {path} ({lines} 行, {chars} 字符)"
                  f" [换行 {_detect_line_ending(full_path)}]")

        if mode == "replace":
            result += f" 文件共 {lines} 行"
            if write_enc != "utf-8":
                result += f" [编码: {write_enc}]"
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
