"""write_file patch 模式、非 UTF-8 编码保留与 prompt 平台信息的测试。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import prompt  # noqa: E402
from tools import create_default_registry  # noqa: E402
from tools.write_file import write_file_handler  # noqa: E402

pytestmark = pytest.mark.fast


@pytest.fixture(autouse=True)
def _in_tmp_project(tmp_path, monkeypatch):
    """让 tmp_path 成为当前项目根目录，避免触发项目外路径确认拦截。"""
    monkeypatch.chdir(tmp_path)


def test_patch_single_match_replaces_and_verifies(tmp_path):
    p = tmp_path / "app.py"
    p.write_text("def greet():\n    return 'hello'\n", encoding="utf-8")

    out = write_file_handler(
        path=str(p),
        mode="patch",
        old_text="    return 'hello'",
        content="    return 'world'",
    )
    assert "局部替换成功" in out, out
    assert p.read_text(encoding="utf-8") == "def greet():\n    return 'world'\n"


def test_patch_empty_content_deletes_via_registry(tmp_path):
    p = tmp_path / "notes.txt"
    p.write_text("line1\nDELETE_ME\nline3\n", encoding="utf-8")

    reg = create_default_registry()
    reg.set_confirm_provider(lambda _: "y")
    out = reg.dispatch("write_file", {
        "path": str(p),
        "mode": "patch",
        "old_text": "DELETE_ME\n",
        "content": "",
    })
    assert "局部替换成功" in out, out
    assert p.read_text(encoding="utf-8") == "line1\nline3\n"


def test_patch_zero_and_multiple_matches(tmp_path):
    p = tmp_path / "dup.txt"
    p.write_text("alpha\nbeta\nalpha\n", encoding="utf-8")

    miss = write_file_handler(path=str(p), mode="patch", old_text="gamma", content="x")
    assert "未在" in miss and "找到" in miss

    multi = write_file_handler(path=str(p), mode="patch", old_text="alpha", content="x")
    assert "匹配到 2 处" in multi and "1, 3" in multi
    assert p.read_text(encoding="utf-8") == "alpha\nbeta\nalpha\n"


def test_patch_missing_old_text_and_missing_file(tmp_path):
    p = tmp_path / "a.txt"
    p.write_text("hi\n", encoding="utf-8")
    err1 = write_file_handler(path=str(p), mode="patch", old_text="", content="x")
    assert "[参数错误]" in err1

    err2 = write_file_handler(path=str(tmp_path / "none.txt"), mode="patch", old_text="a", content="b")
    assert "文件不存在" in err2


def test_patch_confirm_reject_keeps_file(tmp_path):
    p = tmp_path / "c.txt"
    p.write_text("one\ntwo\n", encoding="utf-8")
    out = write_file_handler(
        path=str(p),
        mode="patch",
        old_text="two",
        content="TWO",
        _confirm=lambda _: "n",
    )
    assert "[用户拒绝]" in out
    assert p.read_text(encoding="utf-8") == "one\ntwo\n"


def test_gbk_file_edited_without_unicode_error(tmp_path):
    """GBK 文件在 patch/line/append/overwrite 预览时不得报 UnicodeDecodeError。"""
    p = tmp_path / "gbk.txt"
    p.write_bytes("第一行中文\r\n第二行内容\r\n".encode("gbk"))

    out_patch = write_file_handler(
        path=str(p),
        mode="patch",
        old_text="第二行内容",
        content="第二行已改",
    )
    assert "局部替换成功" in out_patch, out_patch
    raw = p.read_bytes()
    assert raw.decode("gbk") == "第一行中文\r\n第二行已改\r\n"

    out_line = write_file_handler(
        path=str(p),
        mode="line",
        line=1,
        content="首行改写",
    )
    assert "修改行成功" in out_line, out_line
    assert p.read_bytes().decode("gbk") == "首行改写\r\n第二行已改\r\n"

    out_append = write_file_handler(path=str(p), mode="append", content="第三行\n")
    assert "追加成功" in out_append, out_append
    assert p.read_bytes().decode("gbk") == "首行改写\r\n第二行已改\r\n第三行\r\n"

    out_over = write_file_handler(
        path=str(p),
        mode="overwrite",
        content="首行改写\n第二行已改\n第三行\n",
        _confirm=lambda _: "n",
    )
    assert "[跳过]" in out_over or "[用户拒绝]" in out_over


@pytest.mark.parametrize("plat,expected", [
    ("win32", "Windows via git-bash"),
    ("darwin", "macOS"),
    ("linux", "Linux/POSIX"),
])
def test_system_prompt_reports_actual_platform(monkeypatch, plat, expected):
    monkeypatch.setattr(prompt.sys, "platform", plat)
    sp = prompt.build_system_prompt(["terminal"])
    assert expected in sp
