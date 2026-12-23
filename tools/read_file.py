"""
tools/read_file.py — read_file 工具实现

读取指定文件的内容，支持 offset/limit 分页。

=== 为什么需要翻页？===

这个翻页机制不是为了"让用户翻页"设计的，而是给 LLM 自己用的。

流程：
  用户说"看看 core.py"
  → LLM 决定调 read_file("core.py", limit=50)
  → 返回带行号的内容 + 页脚 "[行 1-50 / 共 316 行][继续读取: offset=51]"
  → LLM 看到页脚，知道还有 266 行没读
  → 按需再调 read_file("core.py", offset=51, limit=50)

好处：
- 小文件一次读完，大文件分批读，省 token
- LLM 自己控制"这次读多少"，而不是一次把整个大文件塞进上下文

注意：终端上用户看到的预览被 core.py 第 262 行的 300 字符截断限制，
但回注给 LLM 的是完整结果。翻页机制在 LLM 侧工作，不在终端侧。

=== 确认机制（2026-08-14 定稿） ===

文件内容会随工具结果回注给 LLM(在线 API)，读取前必须让用户知情。
确认交互在 handler 内（路径 + 隐私提示），输入收集与 '/p' 拦截由
core 注入的 _confirm 函数统一处理。_confirm 为 None 时跳过确认。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from colors import paint, CYAN, YELLOW   # noqa: E402
from ui import ui                        # noqa: E402
import workspace                         # noqa: E402

# ============ 编码识别与乱码预警(2026-12-01) ============
# 原来只 open(encoding="utf-8"),非 UTF-8 一律回一句
# "[错误] 文件不是 UTF-8 编码的文本文件" —— 模型拿不到任何补救路径。
# 实测后果(logs/conversation_20261201_194600.json #9):
#   用 python -c 读 PDF 直接 print,终端 cp936 下中文全成 ���;
#   模型没有"这是乱码"的信号,继续拿残片推理,把"模板/七、教学反思"
#   当成不存在。
#
# 现在:按 BOM → UTF-8 → GBK(中文 Windows 的老家底)依次试,
# 并在**输出里明确告诉模型用的哪种编码、哪些行有替换字符**。
# 这不是替模型判断内容对不对 —— 只陈述"我按什么编码读的、有多少可疑字符"。

# 一个字符里出现多少个 U+FFFD 就认为这行可疑
_MOJIBAKE_MARK = "\ufffd"


def _looks_like_text(text: str) -> bool:
    """解码"成功"不等于内容正确。

    ============ 为什么需要这个(2026-12-01 实测) ============
    文件开头是 b"\\xff\\xfe" —— 恰好是 UTF-16LE 的 BOM。UTF-16 会"成功"
    解出满屏字符:rest is fine → 爊獥⁴獩映湩。解码器不报错,模型却读到全错的内容。

    判据(任一命中就认为不像正常文本):
      · 控制字符过多(除 \\t\\n\\r)—— 正常文本几乎没有
      · 私有区/未分配区字符 —— 典型的错位解读产物
    只做"像不像文本"的形状判断,不猜它原本是什么编码 ——
    那是模型的判断,我们只陈述事实。
    """
    if not text:
        return True
    bad = 0
    for ch in text:
        o = ord(ch)
        if ch in "\t\n\r":
            continue
        if o < 0x20 or 0xE000 <= o <= 0xF8FF or o in (0xFFFE, 0xFFFF):
            bad += 1
    return bad / len(text) < 0.02


def _try_decode(raw: bytes) -> tuple[str, str, int]:
    """返回 (文本, 编码名, 替换字符数)。

    ============ 顺序很重要(2026-12-01 实测) ============
    先看 BOM,再按 utf-8 → gbk 试。**不能把 utf-16 放进无脑序列里**:
    b"\\xff\\xfe\\nrest is fine\\n" 开头恰好是 UTF-16LE 的 BOM,
    按 utf-16 解码会"成功"输出 爊獥⁴獩映湩 —— 全是合法汉字,形状检查也放得过。
    UTF-16 是"猜错了代价最大"的编码,所以只在有真 BOM 时才用。

    解码成功后还要过 _looks_like_text(拦控制字符/私有区),
    但那只拦得住明显的错位,拦不住上面这种"碰巧都合法"的。
    所以顺序 + BOM 判断才是主防线。
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig", 0
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            text = raw.decode("utf-16")
            if _looks_like_text(text):
                return text, "utf-16", text.count(_MOJIBAKE_MARK)
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "gbk"):
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        if _looks_like_text(text):
            return text, enc, text.count(_MOJIBAKE_MARK)
    text = raw.decode("utf-8", errors="replace")
    return text, "utf-8(有解码错误)", text.count(_MOJIBAKE_MARK)


# ============ 结构化文档读取(2026-12-01) ============
# 之前 read_file 只管纯文本,模型读 docx 只能自己现写 python 脚本。
# 实测踩到的坑(logs/conversation_20261201_194600.json #450):
#   它写了 `txt[:60]` 只取每段前 60 字,而模板的教学环节表有 107 个段落,
#   "七、教学反思"在第 106 段 —— 于是判断"模板里没有这一栏",
#   花 45 轮把栏目做成独立表格,用户发火后才重新读出来。
#
# 现在 read_file 直接认识 .docx / .pdf,并按**文档自身结构**输出:
#   段落 / 表格逐行逐格,不截断;末尾给出总段落数与"有没有被省略"的结论。
# 关键的取舍:**不做长度裁剪**。裁剪正是上次看漏的根因,
# 宁可输出长一点,也要保证"读到了什么 = 文件里有什么"。
_DOC_EXTS = (".docx", ".pdf")


def _read_docx(path: str) -> str:
    """按 docx 结构输出:段落 + 每张表的每行每格。不截断。"""
    from docx import Document

    d = Document(path)
    out = [f"# {os.path.basename(path)}"]

    paras = [p.text.strip() for p in d.paragraphs]
    shown = [(i, t) for i, t in enumerate(paras) if t]
    out.append(f"\n## 正文段落 (共 {len(paras)} 段, 非空 {len(shown)} 段)")
    for i, t in shown:
        out.append(f"p{i}: {t}")

    out.append(f"\n## 表格 (共 {len(d.tables)} 张)")
    for ti, tbl in enumerate(d.tables):
        out.append(f"\n### 表 {ti}: {len(tbl.rows)} 行 × {len(tbl.columns)} 列")
        for ri, row in enumerate(tbl.rows):
            seen = set()
            for ci, cell in enumerate(row.cells):
                texts = [p.text.strip() for p in cell.paragraphs if p.text.strip()]
                if not texts:
                    continue
                joined = " ⏎ ".join(texts)
                # 合并单元格会让同一格在 row.cells 里出现多次 —— 只报第一次
                key = (id(cell._tc), joined)
                if key in seen or joined in seen:
                    continue
                seen.add(joined)
                out.append(f"  r{ri}c{ci}: {joined}")
    return "\n".join(out)


def _read_pdf(path: str) -> str:
    """按页输出 PDF 文字层。扫描件没有文字层时明确说明。"""
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf

    doc = pymupdf.open(path)
    out = [f"# {os.path.basename(path)} ({len(doc)} 页)"]
    empty = []
    for i, page in enumerate(doc):
        t = page.get_text().strip()
        out.append(f"\n## 第 {i + 1} 页")
        if t:
            out.append(t)
        else:
            empty.append(i + 1)
            out.append("(本页无文字层)")
    doc.close()
    if empty:
        out.append(f"\n[注意] 第 {empty} 页没有文字层 —— 可能是扫描件或纯图片,"
                   "文字内容读不到;需要看图请用 read_image。")
    return "\n".join(out)


def read_file_handler(path: str = "", offset: int = 1, limit: int | None = None, plan: bool = False, _confirm=None) -> str:
    """读取文件内容并返回。

    参数：
    - path: 文件路径
    - offset: 起始行号（1-indexed，默认 1）
    - limit: 最大行数（默认 None，表示全部）
    - plan: **读计划专用模式**(2026-12-02 用户定)。不传 path,直接读本会话的计划。
    - _confirm: core 注入的确认函数(输入收集 + /p 拦截);None 时跳过确认

    ============ plan=True:直接给本会话的计划 ============
    与 write_file 的 plan=True 配套。用户原话:"读计划的规矩是比较清晰
    和固定的,不要让模型自己发挥出计划内容本身以外的事情。"

    模型不需要知道计划存在哪个文件、叫什么名字、会话 id 是多少 ——
    这些都由 turn_context.plan_path() 裁决,和写的那一头用同一份规则。
    两边各拼一次路径正是这次出问题的根因(写认 cw/_plan.md,读只查根目录)。
    """
    if plan:
        import turn_context
        sid = workspace._plan_session_id()
        target = turn_context.plan_path(sid)
        if not os.path.exists(target):
            return ("[本会话还没写计划] 需要写时用 "
                    "write_file(path=\"_plan.md\", plan=True, content=...)。"
                    "简单问答、跑一条命令这类事不需要计划。")
        path = target
    elif not path:
        # schema 里 path 不再是 required(plan=true 时不传),所以这里兜一句
        return "[错误] read_file 缺少 path(读计划请用 plan=true)"

    resolved = workspace.resolve(path)
    # Check metadata only: no contents are read before consent.
    try:
        import stat
        if stat.S_ISDIR(os.stat(resolved).st_mode):
            return f"[错误] 路径是一个目录: {path}"
    except (FileNotFoundError, NotADirectoryError):
        return f"[错误] 文件不存在: {path}"
    except PermissionError:
        return f"[错误] 无权限读取: {path}"
    except (OSError, ValueError) as e:
        return f"[错误] 读取失败: {type(e).__name__}: {e}"

    # ---- 读取前确认 ----
    if _confirm is not None:
        # 走 ui.raw:这是"问用户话"的交互面板,不是对话流
        # (边界见 ui.py 模块头;收口是为了将来 GUI 能接管)
        ui.raw(f"\n  {paint('📖 即将读取文件', CYAN)}: {path}")
        ui.raw(f"     {paint('⚠️ 隐私提示', YELLOW)}: 文件内容将发送给在线模型(LLM API),请确认不含敏感信息。")
        choice = _confirm("     按 Enter 允许读取, 输入 n 取消: ").strip().lower()
        if choice == "n":
            return "[用户取消] 文件未读取"

    # 结构化文档:走专用读取,不进下面的文本分支(也不适用 offset/limit)
    ext = os.path.splitext(resolved)[1].lower()
    if ext in _DOC_EXTS:
        try:
            if ext == ".docx":
                return _read_docx(resolved)
            return _read_pdf(resolved)
        except FileNotFoundError:
            return f"[错误] 文件不存在: {path}"
        except Exception as e:
            return (f"[错误] 解析 {ext} 失败: {type(e).__name__}: {e}\n"
                    f"     可改用 terminal + python 自行读取,或 read_image 看渲染结果")

    try:
        # ============ 相对路径基准统一到 garage(2026-11-03) ============
        # write_file 和 terminal 都是 garage 基准了,read_file 如果还按
        # cwd 解析,就会出现这种返工:
        #     write_file("probe.py") → garage/probe.py
        #     read_file("probe.py")  → 找不到(去 cwd 找了)
        # 三个工具必须同一基准,否则模型读到"不存在"会误以为写失败了。
        with open(resolved, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return f"[错误] 文件不存在: {path}"
    except IsADirectoryError:
        return f"[错误] 路径是一个目录: {path}"
    except PermissionError:
        # Windows 上 open() 一个目录抛出 PermissionError
        if os.path.isdir(resolved):
            return f"[错误] 路径是一个目录: {path}"
        return f"[错误] 无权限读取: {path}"
    except Exception as e:
        return f"[错误] 读取失败: {type(e).__name__}: {e}"

    text, encoding, bad_chars = _try_decode(raw)
    lines = text.splitlines(keepends=True)

    total = len(lines)

    # 校验 offset
    if offset < 1:
        return f"[错误] offset 必须 >= 1（收到 {offset}）"
    if offset > total:
        return (
            f"[错误] offset 超出文件范围：文件共 {total} 行，offset={offset}"
        )

    # 切片
    start = offset - 1
    if limit is not None:
        end = start + limit
    else:
        end = total

    selected = lines[start:end]

    # 原始选中行(不含行号),乱码定位要用
    sel_text = [ln.rstrip("\r\n") for ln in selected]

    # 带行号输出
    output_lines = [
        f"{i}|{line.rstrip()}"
        for i, line in enumerate(selected, start=offset)
    ]

    # 附加页脚信息
    shown = len(selected)
    footer_parts = []
    if shown < total:
        footer_parts.append(f"[行 {offset}-{offset + shown - 1} / 共 {total} 行]")
    if offset > 1 or (limit and offset + limit - 1 < total):
        footer_parts.append(f"[继续读取: offset={offset + shown}]")
    footer = "\n".join(footer_parts)

    body = "\n".join(output_lines)
    tail = f"{body}\n{footer}" if footer else body

    # ============ 编码说明(2026-12-01) ============
    # 只在**非 UTF-8 或有可疑字符**时加,避免每次读纯 UTF-8 都多一行噪音。
    # 目的:让模型知道自己看到的是不是原样 —— 否则它会拿乱码当"内容就长这样"
    # 继续推理(实测:把"模板"读成 ģ�� 后判定"模板里没有这一栏")。
    # 解码统计覆盖整个文件，诊断只针对本次展示的行。
    if bad_chars:
        bad_chars = sum(line.count(_MOJIBAKE_MARK) for line in sel_text)
    if encoding not in ("utf-8", "utf-8-sig") or bad_chars:
        notes = [f"[编码] 按 {encoding} 解码"]
        if bad_chars:
            bad_lines = [i for i, ln in enumerate(sel_text, start=offset)
                         if _MOJIBAKE_MARK in ln]
            notes.append(
                f"[可疑] 含 {bad_chars} 个替换字符(U+FFFD),分布在第 "
                + ", ".join(str(x) for x in bad_lines[:10])
                + (" 等行" if len(bad_lines) > 10 else " 行")
                + " —— 这些位置的真实内容不可信,不要据此下结论;"
                  "可改用 terminal + python 以指定编码读,或用 read_image 看渲染结果")
        tail = "\n".join(notes) + "\n" + tail
    from .registry import ReadReceipt
    return ReadReceipt(tail, resolved, raw)
