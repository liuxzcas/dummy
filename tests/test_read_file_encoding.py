"""
tests/test_read_file_encoding.py — read_file 的编码识别、乱码预警、docx/pdf 读取

============ 为什么(2026-12-01 用户提出) ============
用户:「除了docx读不全,read_file也缺乏一个识别处理编码错误和乱码的机制。」

原实现只 open(encoding="utf-8"),非 UTF-8 一律回
"[错误] 文件不是 UTF-8 编码的文本文件" —— 模型拿不到任何补救路径。

实测后果(logs/conversation_20261201_194600.json):
  · #9 用 python -c 读 PDF 直接 print,cp936 终端下中文全成 ���
  · #450 自己写脚本读 docx,`txt[:60]` 只取每段前 60 字,
    而教学环节表有 107 段,"七、教学反思"在第 106 段 → 判定"模板里没有这一栏"
    → 花 45 轮把它做成独立表格 → 用户发火后才重新读出来

============ 本文件锁的约束 ============
1. GBK / UTF-16 / 带 BOM 的文件要能读出来(不能只说"不是 UTF-8")
2. 真乱码要**定位到具体行**,并明确告诉模型"别据此下结论"
3. 纯 UTF-8 文件**不能多出噪音**(每次读都多一行会让模型困惑)
4. docx 必须读到**跨行合并单元格里的全部段落** —— 这正是上次看漏的地方
5. 合并单元格不能重复输出同一内容(浪费 token 且干扰判断)
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import workspace  # noqa: E402
from tools.read_file import read_file_handler  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini


@pytest.fixture(autouse=True)
def _garage(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "ensure", lambda: str(tmp_path))
    monkeypatch.setattr(workspace, "GARAGE_DIR", str(tmp_path))
    return tmp_path


def _w(tmp_path, name, data: bytes) -> str:
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


# ---------------------------------------------------------------
# 编码识别
# ---------------------------------------------------------------
def test_plain_utf8_has_no_noise(tmp_path):
    """纯 UTF-8 不该多出 [编码] 行 —— 否则每次读文件都多一行废话。"""
    p = _w(tmp_path, "ok.txt", "你好世界\n第二行\n".encode("utf-8"))
    out = read_file_handler(p)
    assert "[编码]" not in out
    assert "[可疑]" not in out
    assert out.startswith("1|你好世界")


def test_gbk_is_read_not_rejected(tmp_path):
    """**核心**:GBK 文件要读出内容,不是一句"不是 UTF-8"打发掉。

    中文 Windows 上 .txt/.py 有大量 GBK 文件(记事本另存的默认编码)。
    """
    p = _w(tmp_path, "gbk.txt", "第一章 总则\n这是GBK内容\n".encode("gbk"))
    out = read_file_handler(p)
    assert "第一章 总则" in out, f"GBK 内容没读出来: {out[:200]}"
    assert "这是GBK内容" in out
    assert "gbk" in out.lower(), "要告诉模型用的哪种编码"


def test_utf8_bom_stripped(tmp_path):
    """带 BOM 的文件不能把 \\ufeff 漏进第一行。"""
    p = _w(tmp_path, "bom.txt", "\ufeff你好".encode("utf-8"))
    out = read_file_handler(p)
    assert "\ufeff" not in out
    assert "你好" in out


def test_utf16_read(tmp_path):
    p = _w(tmp_path, "u16.txt", "这是UTF-16\n第二行\n".encode("utf-16"))
    out = read_file_handler(p)
    assert "这是UTF-16" in out
    assert "第二行" in out


# ---------------------------------------------------------------
# 乱码预警
# ---------------------------------------------------------------
def test_mojibake_warns_with_line_numbers(tmp_path):
    """真乱码要定位到行,并给出可操作的下一步。"""
    data = "你好 ".encode("utf-8") + bytes([0xFF, 0xFE]) + " 正文\n第二行正常\n".encode("utf-8")
    p = _w(tmp_path, "bad.txt", data)
    out = read_file_handler(p)
    assert "[可疑]" in out, "有替换字符时必须预警"
    assert "第 1 行" in out, f"要指出是哪一行: {out[:300]}"
    assert "不要据此下结论" in out, "要明确告诉模型别拿残片推理"
    assert "read_image" in out, "要给补救路径"


def test_mojibake_does_not_abort_read(tmp_path):
    """乱码不能导致整个读取失败 —— 能读的部分照常给出。

    ============ 为什么不用 b"\\xff\\xfe" 开头(2026-12-01) ============
    那恰好是 UTF-16LE 的 BOM。文件真的以它开头时,"按 UTF-16 读"是
    事实上正确的判断 —— 解出 爊獥⁴獩映湩 是把 UTF-8 字节错标成 UTF-16 的
    结果,而**没有任何字节层面的证据能区分这两种情况**。这种文件本身
    就是坏的,不该拿它当测试基线(会逼着实现去猜语义)。

    这里用真实的畸形场景:UTF-8 文本中间混入非法字节。前缀合法,
    所以能正常判定为 UTF-8,只是中间有一段解不开。
    """
    data = "第一行正常\n".encode("utf-8") + b"\x80\x81\x82" + "\n第三行正常\n".encode("utf-8")
    p = _w(tmp_path, "partial.txt", data)
    out = read_file_handler(p)
    assert "第一行正常" in out, "能读的部分必须照常给出"
    assert "第三行正常" in out


# ---------------------------------------------------------------
# docx
# ---------------------------------------------------------------
def _make_docx(tmp_path, deep_para: str, n_filler=60):
    """造一个有"巨长合并单元格"的 docx,模拟真实教案模板的结构。

    ============ 为什么填充段要很长(2026-12-01 实测) ============
    真实模板的教学环节单元格有 107 段、上万字,"七、教学反思"在第 106 段。
    最初的版本只填 60 段短句,结果 `cell.text[:60]` 这类"只取开头"的
    退化实现照样能读到末尾 —— 测试抓不住真正的截断 bug。
    所以每段都要有实际长度,让"只取前 N 字符"必然丢掉末尾。
    """
    from docx import Document
    d = Document()
    d.add_paragraph("封面段落")
    tbl = d.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "教学环节"
    tbl.cell(0, 1).text = "时间分配"
    cell = tbl.cell(1, 0)
    cell.text = "一、回顾复习"
    for i in range(n_filler):
        # 每段 ~40 字,60 段 ≈ 2400 字 —— 足以让 [:60] 之类的截断丢光末尾
        cell.add_paragraph(f"第{i:02d}段：这里是教学环节的正文内容，用来撑长度。")
    # 关键信息在最末尾 —— 正是上次被 txt[:60] 截断掉的位置
    cell.add_paragraph(deep_para)
    p = tmp_path / "tpl.docx"
    d.save(str(p))
    return str(p)


def test_docx_reads_deep_paragraph(tmp_path):
    """**核心断言**:合并单元格末尾的段落必须读到。

    实测踩坑:#450 用 `txt[:60]` 只取每段前 60 字,107 段里第 106 段的
    "七、教学反思"没读到,于是判定"模板里没有这一栏"。
    """
    p = _make_docx(tmp_path, "七、教学反思")
    out = read_file_handler(p)
    assert "七、教学反思" in out, "深埋在合并单元格末尾的段落被漏掉了"


def test_docx_cell_all_paragraphs(tmp_path):
    """单元格里的**每一段**都要出现,不能只取 .text 的一段或开头。

    ============ 为什么单独立一条(2026-12-01) ============
    变异测试发现:把 `[p.text for p in cell.paragraphs]` 退化成
    `[cell.text]`(整格拼成一串)时,只要末尾那一小段还在原文里,
    断言"含教学反思"照样通过。要直接数段落、盯末尾段才能抓住。
    """
    p = _make_docx(tmp_path, "七、教学反思", n_filler=60)
    out = read_file_handler(p)
    # 首段、中间段、末段都要在
    assert "一、回顾复习" in out
    assert "第00段：" in out
    assert "第59段：" in out
    assert "七、教学反思" in out
    # 顺序不能乱(拼成一串也满足"都在",但会破坏 ⏎ 分隔的结构)
    assert out.index("第00段：") < out.index("第59段：") < out.index("七、教学反思")


def test_docx_no_char_truncation(tmp_path):
    """绝不能按字符数截断 —— 这是本次 bug 的直接形态。

    ============ 为什么段落要写长(2026-12-01) ============
    变异 `p.text[:60]` 最初漏网:填充段都在 60 字以内,截了等于没截。
    真实模板里每段动辄上百字,所以这里每段都写到 60 字以上,
    并且断言**段尾**内容还在。
    """
    from docx import Document
    d = Document()
    tbl = d.add_table(rows=1, cols=1)
    cell = tbl.cell(0, 0)
    cell.text = "开头" + "填" * 100 + "←段尾甲"
    cell.add_paragraph("中段" + "充" * 100 + "←段尾乙")
    cell.add_paragraph("七、教学反思")
    p = tmp_path / "long.docx"
    d.save(str(p))

    out = read_file_handler(p)
    assert "←段尾甲" in out, "第一段的结尾被截掉了"
    assert "←段尾乙" in out, "第二段的结尾被截掉了"
    assert "七、教学反思" in out


def test_docx_reports_table_shape(tmp_path):
    """要报出表数和行列数 —— 模型据此判断"我是否看全了"。"""
    p = _make_docx(tmp_path, "七、教学反思")
    out = read_file_handler(p)
    assert "共 1 张" in out
    assert "2 行 × 2 列" in out


def test_docx_dedupes_merged_cells(tmp_path):
    """合并单元格在 row.cells 里会重复出现 —— 不能把同一段输出四遍。"""
    from docx import Document
    d = Document()
    tbl = d.add_table(rows=2, cols=4)
    merged = tbl.cell(0, 0).merge(tbl.cell(0, 3))
    merged.text = "合并的内容只该出现一次"
    tbl.cell(1, 0).text = "独立单元格"
    p = tmp_path / "m.docx"
    d.save(str(p))

    out = read_file_handler(p)
    assert out.count("合并的内容只该出现一次") == 1, out


def test_docx_body_paragraphs_included(tmp_path):
    p = _make_docx(tmp_path, "末尾段")
    out = read_file_handler(p)
    assert "封面段落" in out


def test_docx_body_long_para_not_truncated(tmp_path):
    """正文段落(表格之外)也不能截断。

    变异测试发现:只测"封面段落"这种短句时,`p.text[:60]` 抓不到 ——
    真实的页眉/说明段落经常上百字。
    """
    from docx import Document
    d = Document()
    long_para = "正文开头" + "说" * 120 + "←正文段尾"
    d.add_paragraph(long_para)
    d.add_table(rows=1, cols=1).cell(0, 0).text = "表内"
    p = tmp_path / "body.docx"
    d.save(str(p))

    out = read_file_handler(p)
    assert "←正文段尾" in out, "正文段落被按字符截断了"


def test_docx_does_not_truncate(tmp_path):
    """不截断:长单元格的每一段都要在输出里。"""
    from docx import Document
    d = Document()
    tbl = d.add_table(rows=1, cols=1)
    for i in range(200):
        tbl.cell(0, 0).paragraphs[0].text = "起点"
        tbl.cell(0, 0).add_paragraph(f"段落编号{i}")
    p = tmp_path / "long.docx"
    d.save(str(p))
    out = read_file_handler(p)
    for i in (0, 99, 199):
        assert f"段落编号{i}" in out, f"第 {i} 段被截断了"


# ---------------------------------------------------------------
# 不误伤
# ---------------------------------------------------------------
def test_missing_file_message(tmp_path):
    out = read_file_handler(str(tmp_path / "nope.txt"))
    assert "不存在" in out


def test_directory_message(tmp_path):
    out = read_file_handler(str(tmp_path))
    assert "目录" in out


def test_replacement_outside_slice_has_no_empty_line_warning(tmp_path):
    path = _w(tmp_path, "slice.txt", "a�b\nclean\nc�d".encode())
    assert "[可疑]" not in read_file_handler(path, offset=2, limit=1)
    assert "第 3 行" in read_file_handler(path, offset=3, limit=1)
