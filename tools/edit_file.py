"""
tools/edit_file.py — edit_file 工具实现(2026-12-15)

============ 为什么需要它 ============
`docs/90-research/output-truncation-survey.md` §5 P0:从源头减重。

现状(12-03 唯一一次真实截断): write_file 带了 11,733 字符 content 撞输出上限
被截断 —— 整个文件没写进去,模型重来一遍。

根因是**粒度**:
  · write_file(overwrite) 改一行也要重写整个文件 → 输出体积 = 文件大小
  · write_file(mode="line") 要数**绝对行号**(从 1 开始) —— 模型极不擅长,
    实测 742 次调用里"行号越界: 起始行 0"出现 16 次(它按 0-based 填)

12-03 那个案例里,模型**看到截断提示后自己就改成了分段 append**(成功)——
说明它愿意分段写、也知道该用,只是没有趁手的工具。

edit_file(old_string, new_string):只传**两个小串**:
  · 改几行 → 传那几行 + 替换成什么(几十 ~ 几百 token,不是几千)
  · 用**内容**定位,不用数行号 —— 模型擅长「照着原文抄一段」

============ 设计原则(照 dummy 的:代码只给事实,语义归模型) ============
· `old_string` 必须在文件里**恰好出现一次**(唯一匹配)。
  - 找不到 → 返回事实(「没找到」),不猜「你是不是想改这个」
  - 出现多次 → 返回事实(出现 N 次,列行号),**要求模型给更多上下文**,
    不替它选第一处
· 确认在前、零副作用(同 write_file):先 diff 预览 + y/n,再说改。
· 原子写:`full_path + ".hermes-tmp"` 再 os.replace。
· 路径安全与 write_file 同源(workspace.is_inside_garage /
  workspace.is_inside_project / PROJECT_ROOT)。

============ 与 write_file 的分工 ============
  · 新建文件 / 小文件全覆盖 → write_file
  · 改已有文件的局部 → **edit_file**(本工具)
每个 tool 的 description 里都要写明这一点(见 tools/__init__.py)。
"""

import os

from colors import paint, YELLOW, NEUTRAL, GREEN, RED
from ui import ui
from .registry import FileReceipt, check_before_action, file_version
import workspace


def _cleanup_tmp(tmp_path: str) -> None:
    """删掉写失败时可能留下的 .hermes-tmp 残留(2026-12-15)。"""
    try:
        os.remove(tmp_path)
    except OSError:
        pass      # 不存在 / 删不掉 都不用管


def _show_edit_preview(old: str, new: str, path: str, _confirm) -> bool:
    """展示 old→new 替换的 diff 并确认。返回 True = 用户答 y。

    复用 write_file 的配色习惯:删行红、加行绿。
    """
    import difflib
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    diff = list(difflib.unified_diff(old_lines, new_lines,
                                     fromfile="改前", tofile="改后", n=2))
    for line in diff:
        if line.startswith("+") and not line.startswith("+++"):
            ui.raw(f"  {paint(line.rstrip(), GREEN)}")
        elif line.startswith("-") and not line.startswith("---"):
            ui.raw(f"  {paint(line.rstrip(), RED)}")
        else:
            ui.raw(f"  {line.rstrip()}")

    ui.raw()
    ui.raw(f"  {paint('edit_file 将替换', NEUTRAL)}: {path}")
    ui.raw(f"  替换前 {len(old_lines)} 行 → 替换后 {len(new_lines)} 行")
    ui.raw()
    choice = ""
    while choice not in ("y", "n"):
        choice = _confirm("  输入 y 确认修改 / n 拒绝: ").strip().lower()
    return choice == "y"


def edit_file_handler(path: str, old_string: str, new_string: str,
                      verify: bool = True, _confirm=None) -> str:
    """把 `path` 里的 `old_string` 替换成 `new_string`(恰好一次)。

    参数:
    - path: 文件路径(同 write_file:相对 → garage/,绝对 → 原样)
    - old_string: **要被替换的原文**。必须在文件里**恰好出现一次**。
    - new_string: 替换成什么。空字符串 = 删掉这段。
    - verify: 是否对 .py 做语法检查(同 write_file)
    - _confirm: core 注入的确认函数;None 时跳过确认

    ============ 三条硬约束(照"代码只给事实,语义归模型") ============
    1. `old_string` 为空 → 直接拒(空串会匹配 0 次或无限次,无意义)。
    2. `old_string` 出现 0 次 → 如实返回「没找到」。
       **不给模糊建议**(不猜「你是不是想改这个」)—— 那是替模型做判断。
    3. `old_string` 出现 >1 次 → 如实返回出现次数 + 行号,
       让模型自己补更多上下文来唯一定位。
       实测对照:write_file 的 line 模式也靠唯一性,但它用**行号**定位
       (模型数不对);edit_file 用**内容**定位,模型直接抄原文就能对上。
    """
    if not old_string:
        return "[参数错误] old_string 不能为空 —— edit_file 靠它定位要改哪段。"

    full_path = workspace.resolve(path)

    # ============ 路径安全:与 write_file 同一套判据 ============
    # 照 write_file_handler:in_garage / in_project 两个判断——
    # 都在里面 → 直接写;项目外 → **要确认**(有 _confirm 时问,没有就跳过,
    # 同 write_file 的约定:测试/无人值守时 _confirm=None 意味着不打断)。
    in_garage = workspace.is_inside_garage(full_path)
    in_project = workspace.is_inside_project(full_path)
    if not in_garage and not in_project and _confirm is not None:
        ui.raw(f"   项目: {workspace.PROJECT_ROOT}")
        ui.raw(f"{paint('⚠️ edit_file 试图改项目目录之外的文件', YELLOW)}:")
        ui.raw(f"   目标: {full_path}")
        choice = ""
        while choice not in ("y", "n"):
            choice = _confirm("  输入 y 确认修改 / n 拒绝: ").strip().lower()
        if choice != "y":
            return f"[用户拒绝将修改项目目录之外的文件] 已取消: {path}"

    if not os.path.exists(full_path):
        return (f"[错误] 文件不存在: {path}\n"
                f"  edit_file 只能改已有文件。要新建请用 write_file。")
    if os.path.isdir(full_path):
        return f"[错误] 这是一个目录,不是文件: {path}"

    # ============ 读文件:按 BOM / UTF-8 / GBK 依次试(2026-12-15) ============
    # 原来是 `open(full_path, "r", encoding="utf-8")` + catch (PermissionError, OSError)。
    # GBK 文件/含非法字节时抛 **UnicodeDecodeError** —— 它是 ValueError 子类,
    # 不是 OSError,所以被漏掉 → 穿透到 ToolRegistry.dispatch →
    #   "[ToolDispatch] edit_file 执行异常: UnicodeDecodeError: ..."
    # 模型看不到可操作的提示。
    #
    # 复用 read_file 的 `_try_decode`(它已经处理 BOM / UTF-16 BOM / GBK)。
    # **写回也要用同一个编码** —— 否则会把 GBK 文件改坏成乱码。
    from .read_file import _try_decode
    try:
        with open(full_path, "rb") as f:
            raw = f.read()
    except (PermissionError, OSError) as e:
        return f"[错误] 读取失败: {type(e).__name__}: {e}"

    old_content, enc, bad = _try_decode(raw)
    # 换行:记下原文件的风格,读时统一成 \n 再比(同 open(..., "r") 的
    # universal-newlines 行为 —— 原来的写法靠它,改成 rb 后不自动转,测试红了)。
    # 写回时按原风格还原,别把 LF 文件改成 CRLF。
    _crlf = old_content.count("\r\n")
    _lf = old_content.count("\n") - _crlf
    _newline = "\r\n" if _crlf and not _lf else "\n"
    old_content = old_content.replace("\r\n", "\n")

    # 「有解码错误」的编码名不能用来写回 —— 名字里带"(有解码错误)",
    # 且内容已经含 U+FFFD 替换字符。写回等于把坏内容固化进文件。
    if "(" in enc or enc.startswith("utf-8("):
        return (f"[错误] {path} 不是可安全解码的文本文件"
                f"(按 utf-8/gbk 都解不干净,有 {bad} 处替换字符)。\n"
                f"  edit_file 改不了它 —— 它不知道原本是什么编码,"
                f"硬改会把文件写坏。\n"
                f"  (可以先用 terminal 的 python 以指定编码读,确认要改什么)")

    # ============ 唯一性检查 ============
    count = old_content.count(old_string)
    if count == 0:
        return (f"[未找到] old_string 在 {path} 里出现 0 次 —— 原文对不上。\n"
                f"  请先用 read_file 看一眼当前内容,把要改的那段原样抄进来。\n"
                f"  (edit_file 不做「差不多的匹配」,省得改错地方)")
    if count > 1:
        # 列出行号帮模型定位
        starts = []
        pos = 0
        while True:
            pos = old_content.find(old_string, pos)
            if pos < 0:
                break
            starts.append(old_content.count("\n", 0, pos) + 1)
            pos += max(1, len(old_string))
        line_nums = ", ".join(str(n) for n in starts[:10])
        more = f" … 等 {len(starts)} 处" if len(starts) > 10 else ""
        return (f"[不唯一] old_string 在 {path} 里出现了 {count} 次"
                f"(第 {line_nums} 行{more})。\n"
                f"  请把 old_string 写得**更长一点**(带上前后几行上下文),"
                f"让它只匹配一处。\n"
                f"  (edit_file 不替你选 —— 改错地方比不改更麻烦)")

    new_content = old_content.replace(old_string, new_string, 1)

    # ============ 无变化直接返回(2026-12-15) ============
    # old_string == new_string 时 new_content 与 old_content 相同 ——
    # 原来还要走一遍 diff 预览 + 确认 + 重写(写了个一模一样的文件)。
    # 同 write_file 的「[跳过] 文件内容无变化」。
    if new_content == old_content:
        return "[跳过] 文件内容无变化"

    # ============ 确认(在改之前,零副作用) ============
    if _confirm is not None:
        if not _show_edit_preview(old_string, new_string, path, _confirm):
            return "[用户拒绝] 修改已取消"

    check_before_action()
    # ============ 原子写 ============
    try:
        tmp_path = full_path + ".hermes-tmp"
        # 用**读进来的那个编码**写回 —— 否则 GBK 文件会被写成乱码
        # (原来写死 encoding="utf-8")。
        # newline="" —— 别让 Python 的通用换行转成平台默认(Windows 会转 CRLF)。
        # 换行风格已经按原文件还原好了(见 _newline),这里原样写出去。
        out_text = (new_content if _newline == "\n"
                    else new_content.replace("\n", _newline))
        with open(tmp_path, "w", encoding=enc, newline="") as f:
            f.write(out_text)
        existed = os.path.lexists(full_path)
        version = file_version(tmp_path) if workspace.active_task_id() else None
        os.replace(tmp_path, full_path)
    except PermissionError:
        return f"[错误] 无权限写入: {path}"
    except UnicodeEncodeError as e:
        # ============ 编码写不进去(2026-12-15 加) ============
        # 目标文件是 GBK(等非 utf-8 编码),而 new_string 带了这个编码
        # 表示不了的字符(如 emoji)。**UnicodeEncodeError 是 ValueError
        # 子类,不是 OSError**(except OSError 抓不住)→ 会穿透到
        # ToolRegistry.dispatch → "[ToolDispatch] edit_file 执行异常: ..."。
        #
        # 另外 write 失败时 .hermes-tmp 可能已留下半截 —— 清掉。
        _cleanup_tmp(tmp_path)
        return (f"[错误] 写不进 {enc} 编码: {path}\n"
                f"  new_string 里有 {enc} 表示不了的字符({e.reason})。\n"
                f"  这个文件是 {enc} 编码的 —— edit_file 不会悄悄改它的编码。\n"
                f"  (可以改用 write_file 整份重写成 utf-8,或把那个字符换成 "
                f"{enc} 能表示的)")
    except OSError as e:
        _cleanup_tmp(tmp_path)
        return f"[错误] 写入失败: {type(e).__name__}: {e}"

    # ============ 结果 ============
    removed = old_string.count("\n") + (0 if old_string.endswith("\n") else 1)
    added = new_string.count("\n") + (0 if not new_string or new_string.endswith("\n") else 1)
    result = (f"修改成功: {path} (替换了 {removed} 行 → {added} 行, "
              f"文件共 {len(new_content.splitlines())} 行)")
    # 非 utf-8 时告诉模型用的什么编码(同 read_file 的做法 —— 不告诉它,
    # 它会以为文件本来就是 utf-8)
    if enc not in ("utf-8", "utf-8-sig"):
        result += f" [编码: {enc}]"

    verification = None
    # ---- 语法检查(仅 .py) ----
    if verify:
        ext = os.path.splitext(full_path)[1].lower()
        if ext == ".py":
            import py_compile
            try:
                py_compile.compile(full_path, doraise=True)
                verification = "语法检查通过"
            except py_compile.PyCompileError as e:
                verification = "语法检查失败"
                result += f"\n⚠️  语法检查未通过:\n{e}"
    return FileReceipt(result, full_path, existed, verification, version)
