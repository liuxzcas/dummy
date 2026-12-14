"""tests/test_write_file_encoding.py — write_file 读非 UTF-8 文件(2026-12-15)

============ 为什么有它 ============
write_file 的三个 mode(overwrite / append / line)各自 `open(..., "r",
encoding="utf-8")`,而整个 handler 只 catch 了 (PermissionError,
IsADirectoryError, OSError)。

**UnicodeDecodeError 是 ValueError 的子类,不是 OSError** —— 漏掉 →
穿透到 ToolRegistry.dispatch → "[ToolDispatch] write_file 执行异常:
UnicodeDecodeError: ..."。

模型看不到可操作的提示。GBK 文件在中文 Windows 上很常见
(.bat / 老 .txt / .reg)。
"""
import pytest

from tools.write_file import write_file_handler


pytestmark = pytest.mark.fast


class TestNonUtf8:

    def test_gbk_overwrite_reads_ok(self, tmp_path):
        """**核心断言**:GBK 文件 overwrite 不抛异常。"""
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文内容\n".encode("gbk"))
        out = write_file_handler(str(p), "新的内容\n", mode="overwrite",
                                 _confirm=lambda _p="": "y")
        assert "写入成功" in out

    def test_gbk_append_reads_ok(self, tmp_path):
        """append 模式也要能读 GBK 文件。"""
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文内容\n".encode("gbk"))
        out = write_file_handler(str(p), "追加行\n", mode="append",
                                 _confirm=lambda _p="": "y")
        assert "追加成功" in out

    def test_gbk_line_reads_ok(self, tmp_path):
        """line 模式也要能读 GBK 文件(原来这里也是 utf-8 硬编码)。"""
        p = tmp_path / "gbk.txt"
        p.write_bytes("第一行\n中文内容\n".encode("gbk"))
        out = write_file_handler(str(p), "新的第二行", mode="line", line=2,
                                 line_end=2, _confirm=lambda _p="": "y")
        assert "修改行成功" in out

    def test_undecodable_reports_error_not_crash(self, tmp_path):
        """解不干净的文件 → 返回可读错误,**不抛异常**。"""
        p = tmp_path / "bad.bin"
        p.write_bytes(b"\xff\xff\xff\xff hello")
        out = write_file_handler(str(p), "x", mode="overwrite",
                                 _confirm=lambda _p="": "y")
        assert "[错误]" in out
        assert "读取失败" in out
