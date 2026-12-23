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

    def test_gbk_append_preserves_encoding_and_crlf(self, tmp_path):
        """append 写回 GBK + CRLF 文件，必须保留原编码与 CRLF。"""
        p = tmp_path / "gbk_crlf.txt"
        p.write_bytes("中文\r\n".encode("gbk"))
        out = write_file_handler(str(p), "追加\n", mode="append",
                                 _confirm=lambda _p="": "y")
        assert "追加成功" in out
        raw = p.read_bytes()
        assert raw.decode("gbk") == "中文\r\n追加\r\n"
        with pytest.raises(UnicodeDecodeError):
            raw.decode("utf-8")
        assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")

    def test_gbk_line_preserves_encoding_and_crlf(self, tmp_path):
        """line 模式写回 GBK + CRLF 文件，必须保留原编码与 CRLF。"""
        p = tmp_path / "gbk_line.txt"
        p.write_bytes("第一行\r\n第二行\r\n".encode("gbk"))
        out = write_file_handler(str(p), "新二行", mode="line", line=2,
                                 _confirm=lambda _p="": "y")
        assert "修改行成功" in out
        raw = p.read_bytes()
        assert raw.decode("gbk") == "第一行\r\n新二行\r\n"
        assert b"\n" not in raw.replace(b"\r\n", b"")

    def test_gbk_unicode_encode_error_cleans_tmp(self, tmp_path):
        """往 GBK 文件追加无法编码的字符时，返回错误并清理 .hermes-tmp。"""
        p = tmp_path / "gbk.txt"
        orig = "中文\r\n".encode("gbk")
        p.write_bytes(orig)
        out = write_file_handler(str(p), "🎉", mode="append",
                                 _confirm=lambda _p="": "y")
        assert "[错误]" in out and "gbk" in out
        assert p.read_bytes() == orig
        assert not (tmp_path / "gbk.txt.hermes-tmp").exists()

    def test_os_replace_failure_cleans_tmp(self, tmp_path, monkeypatch):
        """os.replace 抛 OSError 时必须清理 .hermes-tmp。"""
        import os
        p = tmp_path / "a.txt"
        p.write_text("old\n", encoding="utf-8")

        def boom(_src, _dst):
            raise OSError("disk full")

        monkeypatch.setattr(os, "replace", boom)
        out = write_file_handler(str(p), "new\n", mode="overwrite",
                                 _confirm=lambda _p="": "y")
        assert "[错误]" in out
        assert not (tmp_path / "a.txt.hermes-tmp").exists()

    def test_overwrite_can_still_convert_gbk_to_utf8_with_warning(self, tmp_path, capsys):
        """overwrite 仍支持重写为 utf-8，且在 diff 预览前提示编码转换。"""
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文\n".encode("gbk"))
        out = write_file_handler(str(p), "新内容🎉\n", mode="overwrite",
                                 _confirm=lambda _p="": "y")
        assert "写入成功" in out
        assert p.read_text(encoding="utf-8") == "新内容🎉\n"
        captured = capsys.readouterr()
        assert "转成 utf-8" in captured.out


@pytest.mark.parametrize("encoding,bom", [("utf-16-be", b"\xfe\xff"), ("utf-16-le", b"\xff\xfe")])
@pytest.mark.parametrize("mode", ["append", "line"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("allow", [True, False])
def test_utf16_preserves_byte_order(tmp_path, encoding, bom, mode, newline, allow):
    path = tmp_path / "source.txt"
    original = newline.join(["甲", "乙", "丙", ""])
    raw = bom + original.encode(encoding)
    path.write_bytes(raw)

    def confirm(prompt):
        if "确认追加" in prompt or "确认修改" in prompt:
            return "y" if allow else "n"
        return "y"  # temporary directory outside the project

    result = write_file_handler(str(path), "新🙂\n", mode=mode,
                                line=2 if mode == "line" else None, _confirm=confirm)
    if allow:
        assert "成功" in result
        expected = original + "新🙂" + newline if mode == "append" else original.replace("乙", "新🙂")
        assert path.read_bytes() == bom + expected.encode(encoding)
    else:
        assert "取消" in result
        assert path.read_bytes() == raw
