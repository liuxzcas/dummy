"""tests/test_edit_file.py — edit_file 工具(2026-12-15 新增)

============ 为什么有它 ============
`docs/90-research/output-truncation-survey.md` §5 P0:从源头减重。

12-03 唯一一次真实截断:write_file 带 11,733 字符 content 撞输出上限。
根因是粒度 —— write_file(overwrite) 改一行也要重写整个文件;
write_file(mode="line") 要数绝对行号(模型极不擅长:742 次调用里
"行号越界: 起始行 0" 出现 16 次)。

edit_file(old_string, new_string):按**内容**定位要改的那段,
只传两个小串。

============ 本文件锁住什么 ============
  · 唯一匹配:找不到 → 如实说 0 次;多处 → 列出出现次数与行号、不替你选
  · 只替一次(replace(..., 1)) —— 不会把不要改的地方也改了
  · 空 old_string 被拒
  · 确认在前、零副作用(回 n → 文件内容不变)
  · 原子写(没有 .hermes-tmp 残留)
  · .py 语法检查(verify=True 时)
  · schema required 只含三个真必填参数
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import create_default_registry        # noqa: E402
from tools.write_file import write_file_handler


def edit_file_handler(path, old_string, new_string, verify=True, _confirm=lambda _: "y"):
    """临时文件在项目外，显式授权；所有替换用例直接走新入口。"""
    return write_file_handler(path, new_string, mode="replace", old_string=old_string,
                              verify=verify, _confirm=_confirm)


pytestmark = pytest.mark.core


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


# ============================================================
# ① 正常路:唯一匹配、成功替换
# ============================================================
class TestHappyPath:

    @pytest.mark.parametrize("before,after,total", [
        (b"old", b"new", 1),
        (b"old\n", b"new\n", 1),
        (b"old\r\n", b"new\r\n", 1),
        (b"old\n\n", b"new\n\n", 2),
        (b"old", b"", 0),
    ])
    def test_line_count_matches_read_view(self, tmp_path, before, after, total):
        from tools.read_file import read_file_handler
        from tools.write_file import write_file_handler

        p = tmp_path / "lines.txt"
        p.write_bytes(before)
        out = edit_file_handler(str(p), "old", "new" if after else "")
        assert f"文件共 {total} 行" in out
        assert p.read_bytes() == after
        view = read_file_handler(str(p))
        if total:
            assert sum(line.startswith(f"{i}|") for line in view.splitlines()
                       for i in range(1, total + 1)) == total
        else:
            assert "文件共 0 行" in view
        # A write receipt uses the same convention, including an empty file.
        out = write_file_handler(str(tmp_path / "written.txt"),
                                 after.decode().replace("\r\n", "\n"),
                                 _confirm=lambda _: "y")
        assert f"({total} 行," in out

    def test_replace_one_occurrence(self, tmp_path):
        f = _write(tmp_path, "a.txt", "hello\nworld\n")
        out = edit_file_handler(f, "world", "there")
        assert "修改成功" in out
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "hello\nthere\n"

    def test_delete_with_empty_new_string(self, tmp_path):
        f = _write(tmp_path, "a.txt", "a\nb\nc\n")
        edit_file_handler(f, "b\n", "")
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "a\nc\n"

    def test_multiline_old_string(self, tmp_path):
        f = _write(tmp_path, "a.py", "def f():\n    return 1\n\ndef g():\n    return 2\n")
        out = edit_file_handler(f, "def f():\n    return 1\n", "def f():\n    return 99\n")
        assert "修改成功" in out
        assert "return 99" in (tmp_path / "a.py").read_text(encoding="utf-8")

    def test_only_first_of_duplicate_replaced_when_unique(self, tmp_path):
        """old_string 只出现一次时,替换后不改变其它内容。"""
        f = _write(tmp_path, "a.txt", "x\nfoo\ny\nbar\n")
        edit_file_handler(f, "foo", "FOO")
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "x\nFOO\ny\nbar\n"


# ============================================================
# ② 唯一性约束(本工具的核心设计)
# ============================================================
class TestUniqueness:

    def test_not_found_reports_zero(self, tmp_path):
        """找不到 → 如实报 0 次,不给模糊匹配建议。"""
        f = _write(tmp_path, "a.txt", "hello\n")
        out = edit_file_handler(f, "NOT_THERE", "x")
        assert "0 次" in out or "未找到" in out
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "hello\n"

    def test_multiple_occurrences_reports_and_refuses(self, tmp_path):
        """出现多次 → 拒绝修改,并列出出现位置。"""
        f = _write(tmp_path, "a.txt", "x\ny\nx\ny\n")
        out = edit_file_handler(f, "x", "Z")
        assert "不唯一" in out and "2" in out
        # 文件没变
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "x\ny\nx\ny\n"

    def test_multiple_reports_line_numbers(self, tmp_path):
        f = _write(tmp_path, "a.txt", "a\nfoo\nb\nfoo\nc\n")
        out = edit_file_handler(f, "foo", "Z")
        assert "第 2, 4 行" in out

    def test_longer_context_resolves_ambiguity(self, tmp_path):
        """模型补上下文后能唯一定位 —— 这是它该走的下一步。"""
        f = _write(tmp_path, "a.txt", "a\nfoo\nb\nfoo\nc\n")
        out = edit_file_handler(f, "b\nfoo\n", "b\nBAR\n")
        assert "修改成功" in out
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "a\nfoo\nb\nBAR\nc\n"

    def test_empty_old_string_rejected(self, tmp_path):
        f = _write(tmp_path, "a.txt", "x\n")
        out = edit_file_handler(f, "", "y")
        assert "不能为空" in out
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "x\n"


# ============================================================
# ③ 文件状态:不存在 / 目录
# ============================================================
class TestFileState:

    def test_missing_file(self, tmp_path):
        out = edit_file_handler(str(tmp_path / "nope.txt"), "a", "b")
        assert "不存在" in out

    def test_directory_rejected(self, tmp_path):
        out = edit_file_handler(str(tmp_path), "a", "b")
        assert "目录" in out


# ============================================================
# ④ 确认 & 原子写
# ============================================================
class TestConfirmAndAtomic:

    def test_confirm_no_keeps_file(self, tmp_path):
        """回 n → 文件内容不变(确认在前、零副作用)。"""
        f = _write(tmp_path, "a.txt", "hello\n")
        out = edit_file_handler(f, "hello", "bye", _confirm=lambda _p: "n")
        assert "用户拒绝" in out or "取消" in out
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "hello\n"

    def test_confirm_yes_applies(self, tmp_path):
        f = _write(tmp_path, "a.txt", "hello\n")
        out = edit_file_handler(f, "hello", "bye", _confirm=lambda _p: "y")
        assert "修改成功" in out
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "bye\n"

    def test_no_tmp_leftover(self, tmp_path):
        f = _write(tmp_path, "a.txt", "hello\n")
        edit_file_handler(f, "hello", "bye", _confirm=lambda _p: "y")
        assert not (tmp_path / "a.txt.hermes-tmp").exists()

    def test_confirm_none_skips(self, tmp_path, monkeypatch):
        """项目内允许无确认提供者，项目外必须显式确认。"""
        f = _write(tmp_path, "a.txt", "hello\n")
        import workspace
        assert "取消" in edit_file_handler(f, "hello", "bye", _confirm=None)
        assert (tmp_path / "a.txt").read_text() == "hello\n"
        monkeypatch.setattr(workspace, "GARAGE_DIR", str(tmp_path))
        edit_file_handler(f, "hello", "bye", _confirm=None)
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "bye\n"


# ============================================================
# ⑤ .py 语法检查
# ============================================================
class TestPythonVerify:

    def test_broken_python_reports_syntax_error(self, tmp_path):
        f = _write(tmp_path, "a.py", "x = 1\n")
        out = edit_file_handler(f, "x = 1", "def f(:", _confirm=lambda _p: "y")
        assert "语法检查未通过" in out

    def test_valid_python_passes(self, tmp_path):
        f = _write(tmp_path, "a.py", "x = 1\n")
        out = edit_file_handler(f, "x = 1", "x = 2", _confirm=lambda _p: "y")
        assert "修改成功" in out
        assert "语法检查未通过" not in out

    def test_verify_false_skips_check(self, tmp_path):
        f = _write(tmp_path, "a.py", "x = 1\n")
        out = edit_file_handler(f, "x = 1", "def f(:", verify=False,
                                _confirm=lambda _p: "y")
        assert "修改成功" in out
        assert "语法检查未通过" not in out


# ============================================================
# ⑥ 注册:名称 / required / schema 全
# ============================================================
class TestRegistration:

    def test_registered_with_name(self):
        reg = create_default_registry()
        assert "edit_file" not in reg.list_tools()
        schemas = {t["function"]["name"]: t["function"] for t in reg.get_tool_definitions()}
        assert "edit_file" not in schemas
        params = schemas["write_file"]["parameters"]
        assert set(params["required"]) == {"path", "content"}
        assert "replace" in params["properties"]["mode"]["enum"]
        assert "old_string" in params["properties"]
        assert "replace" in schemas["write_file"]["description"]

    def test_replace_requires_original(self):
        reg = create_default_registry()
        assert reg._missing_required("write_file", dict(path="p", mode="replace", content="")) == ["old_string"]

    def test_confirm_flag_true(self):
        """edit_file 会改文件 → confirm=True(走确认通道)。"""
        # 用 dispatch 测:没有 confirm provider 时会走 _confirm is None?
        # 这里只查 schema 上带 confirm 的事实 —— registry 里 confirm 是 Tool 字段
        reg = create_default_registry()
        tool = reg._tools["write_file"]
        assert tool.confirm is True


# ============================================================
# ⑦ prompt.py 里有没有说清楚用哪个工具
# ============================================================
class TestPromptMentions:

    def test_prompt_mentions_edit_file_and_heredoc(self):
        import prompt
        out = prompt.build_system_prompt(["plan", "write_file", "terminal"])
        assert "edit_file" not in out and "replace" in out and "old_string" in out
        assert "heredoc" in out.lower() or "EOF" in out

# ============================================================
# 编码:GBK 文件能改,且写回还是 GBK(2026-12-15)
# ============================================================
class TestNonUtf8Encoding:
    """原来 edit_file 写死 utf-8 读 → GBK 文件抛 UnicodeDecodeError。

    UnicodeDecodeError 是 ValueError 子类、不是 OSError →
    原 except (PermissionError, OSError) 抓不住 → 穿透到 dispatch →
    `[ToolDispatch] edit_file 执行异常: UnicodeDecodeError: ...`。
    """

    def test_gbk_file_can_be_edited(self, tmp_path):
        """**核心断言**:GBK 文件能改,不抛异常。"""
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文内容\n第二行\n".encode("gbk"))
        out = edit_file_handler(str(p), "中文内容", "新的内容")
        assert "修改成功" in out
        assert "编码: gbk" in out, "没告诉模型用的什么编码"

    def test_gbk_stays_gbk(self, tmp_path):
        """写回还是 GBK —— 不能被改成 utf-8。"""
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文内容\n".encode("gbk"))
        edit_file_handler(str(p), "中文内容", "新的内容")
        raw = p.read_bytes()
        assert raw.decode("gbk") == "新的内容\n"
        try:
            raw.decode("utf-8")
            assert False, "被改成 utf-8 了 —— 会把 GBK 文件破坏掉"
        except UnicodeDecodeError:
            pass          # 还是 gbk ✓

    def test_undecodable_file_reports_error_not_crash(self, tmp_path):
        """解不干净的文件 → 返回可读错误,**不抛异常**。"""
        p = tmp_path / "bad.bin"
        p.write_bytes(b"\xff\xff\xff\xff hello")
        out = edit_file_handler(str(p), "hello", "x")
        assert "[错误]" in out
        assert "解码" in out or "替换字符" in out

    def test_utf8_file_has_no_encoding_tag(self, tmp_path):
        """utf-8 文件不加 [编码:] 尾巴 —— 避免每次都说噪音。"""
        f = _write(tmp_path, "a.txt", "hello\n")
        out = edit_file_handler(f, "hello", "bye")
        assert "编码:" not in out


class TestNewlinePreserved:
    """换行风格要保留(2026-12-15 改 rb 读之后才有这个要求)。"""

    def test_lf_stays_lf(self, tmp_path):
        p = tmp_path / "lf.txt"
        p.write_bytes(b"a\nb\nc\n")
        edit_file_handler(str(p), "b", "B")
        assert p.read_bytes() == b"a\nB\nc\n"

    def test_crlf_stays_crlf(self, tmp_path):
        p = tmp_path / "crlf.txt"
        p.write_bytes(b"a\r\nb\r\nc\r\n")
        edit_file_handler(str(p), "b", "B")
        assert p.read_bytes() == b"a\r\nB\r\nc\r\n"

# ============================================================
# 两个边缘细节(2026-12-15 晚)
# ============================================================
class TestNoOpEdit:
    """old_string == new_string 要直接返回「无变化」,不走预览/重写。

    同 write_file 的「[跳过] 文件内容无变化」。
    """

    def test_same_string_returns_skip(self, tmp_path):
        f = _write(tmp_path, "a.txt", "hello\n")
        out = edit_file_handler(f, "hello", "hello")
        assert "无变化" in out or "跳过" in out

    def test_same_string_does_not_ask_confirm(self, tmp_path, monkeypatch):
        """**不触发"确认修改"** —— 无变化就不该让用户答 y/n。

        注:`tmp_path` 是项目外 → 会先问一次「要不要改项目外的文件」
        (和 write_file 同序:路径外确认在前)。所以这里把 garage 指到
        tmp_path,让路径在项目内 —— 排除掉那个确认,只看"无变化"这一步。
        """
        import workspace
        monkeypatch.setattr(workspace, "ensure", lambda: str(tmp_path))
        monkeypatch.setattr(workspace, "GARAGE_DIR", str(tmp_path))
        f = _write(tmp_path, "a.txt", "hello\n")
        asked = []
        def _confirm(prompt):
            asked.append(prompt)
            return "y"
        out = edit_file_handler(f, "hello", "hello", _confirm=_confirm)
        assert not asked, f"无变化时不该调 _confirm: {asked}"
        assert "无变化" in out or "跳过" in out

    def test_same_string_does_not_touch_file(self, tmp_path):
        """**文件 mtime 不变** —— 没重写。"""
        f = _write(tmp_path, "a.txt", "hello\n")
        before = (tmp_path / "a.txt").stat().st_mtime_ns
        edit_file_handler(f, "hello", "hello")
        after = (tmp_path / "a.txt").stat().st_mtime_ns
        assert before == after


class TestEncodeErrorOnWriteback:
    """GBK 文件 + new_string 带 GBK 表示不了的字符(如 emoji)。

    UnicodeEncodeError 是 ValueError 子类、不是 OSError ——
    原 except OSError 抓不住,会穿透到 dispatch。
    """

    def test_gbk_with_emoji_reports_error_not_crash(self, tmp_path):
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文内容\n".encode("gbk"))
        out = edit_file_handler(str(p), "中文内容", "新的内容 😀")
        assert "[错误]" in out
        assert "gbk" in out.lower()

    def test_file_unchanged_after_encode_error(self, tmp_path):
        """**写失败,文件不能被改坏**。"""
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文内容\n".encode("gbk"))
        edit_file_handler(str(p), "中文内容", "新的内容 😀")
        assert p.read_bytes() == "中文内容\n".encode("gbk")

    def test_no_tmp_leftover_after_encode_error(self, tmp_path):
        """**不留 .hermes-tmp 残留**。"""
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文内容\n".encode("gbk"))
        edit_file_handler(str(p), "中文内容", "新的内容 😀")
        assert not (tmp_path / "gbk.txt.hermes-tmp").exists()



def test_replace_dispatch_never_falls_back_to_overwrite(tmp_path):
    reg = create_default_registry()
    reg.set_confirm_provider(lambda _: "y")
    p = tmp_path / "file.txt"
    p.write_bytes(b"aaa\r\nkeep\n")
    for args in ({"old_string": "aaa"}, {"old_string": None}, {"mode": "replace"},
                 {"mode": "replace", "old_string": "aa"}, {"mode": "replace", "old_string": "absent"}):
        result = reg.dispatch("write_file", dict(path=str(p), content="", **args))
        assert "成功" not in result and p.read_bytes() == b"aaa\r\nkeep\n"
    result = reg.dispatch("write_file", dict(path=str(p), mode="replace", old_string="aaa\n", content=""))
    assert "修改成功" in result and p.read_bytes() == b"keep\n"


@pytest.mark.parametrize("enc,bom", [("utf-16-be", b"\xfe\xff"), ("utf-16-le", b"\xff\xfe")])
def test_replace_preserves_utf16_and_unmatched_lines(tmp_path, enc, bom):
    p = tmp_path / "source.txt"
    p.write_bytes(bom + "a\r\nb\r\nc\n".encode(enc))
    result = write_file_handler(str(p), "新\n", mode="replace", old_string="b\n", _confirm=lambda _: "y")
    assert "修改成功" in result
    assert p.read_bytes() == bom + "a\r\n新\r\nc\n".encode(enc)
