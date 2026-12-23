"""
tests/test_prompt_os_info.py — system prompt 的环境信息段(2026-12-08)

============ 为什么单独立一个文件 ============
原来的实现在 prompt.py:195 写死了:

    os_info = f"{sys.platform} (Windows via git-bash)"

括号里那半句是硬编码。在 Windows 上碰巧对,在 Linux/macOS 上就变成
谎话 —— `sys.platform = "linux"` 会渲染成:

    - 操作系统: linux (Windows via git-bash)

危害:模型看到这句会以为能用 git-bash 的路径风格、能跑 cygpath、
能把 /c/Users 当有效路径,于是生成一堆在 Linux 上必然失败的命令。
这比不写还糟 —— 不写时模型会先探测,看到错信息反而直接动手。

本文件锁住:环境描述必须随 sys.platform 变化,不能有任何平台假设外溢。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import prompt as P  # noqa: E402

pytestmark = pytest.mark.core


def _with_platform(monkeypatch, value):
    monkeypatch.setattr(P.sys, "platform", value)
    if value == "win32":
        monkeypatch.setattr("tools.terminal.available_shells", lambda: {"git-bash": "bash.exe"})


# ---------------------------------------------------------------- 核心:不能写死
@pytest.mark.parametrize("plat", ["linux", "darwin", "freebsd13"])
def test_non_windows_has_no_gitbash_claim(monkeypatch, plat):
    """**核心断言**:非 Windows 平台不能出现 "git-bash"。

    这是原 bug 的直接复现 —— 写死时任何平台都会带上那句。
    """
    _with_platform(monkeypatch, plat)
    info = P._describe_os()
    assert "git-bash" not in info.lower(), \
        f"{plat} 平台不该提 git-bash: {info!r}"
    assert "Windows" not in info, f"{plat} 平台不该提 Windows: {info!r}"


def test_windows_mentions_git_bash(monkeypatch):
    """Windows 上**要**说明 shell 是 git-bash —— 因为路径是 MSYS 风格。"""
    _with_platform(monkeypatch, "win32")
    info = P._describe_os()
    assert "git-bash" in info.lower(), f"Windows 该说明 shell: {info!r}"
    assert "/c/" in info, "应该提示 MSYS 风格路径"


@pytest.mark.parametrize("plat", ["win32", "linux", "darwin", "freebsd13"])
def test_always_reports_actual_platform(monkeypatch, plat):
    """无论如何都要如实报出 sys.platform —— 那是唯一的真实依据。"""
    _with_platform(monkeypatch, plat)
    assert plat in P._describe_os()


# ---------------------------------------------------------------- 渲染进最终 prompt
def test_rendered_prompt_has_correct_os_line(monkeypatch):
    """最终 system prompt 里的「操作系统:」那行要跟着平台走。"""
    _with_platform(monkeypatch, "linux")
    sp = P.build_system_prompt(["terminal"])
    line = [l for l in sp.splitlines() if "操作系统" in l]
    assert line, "system prompt 里没有操作系统行"
    assert "git-bash" not in line[0].lower(), f"linux 不该有 git-bash: {line[0]!r}"


def test_rendered_prompt_windows_line(monkeypatch):
    """Windows 上渲染结果要带 git-bash 说明。"""
    _with_platform(monkeypatch, "win32")
    sp = P.build_system_prompt(["terminal"])
    line = [l for l in sp.splitlines() if "操作系统" in l]
    assert line and "git-bash" in line[0].lower()


# ---------------------------------------------------------------- 别把别的段改坏
def test_prompt_still_has_other_sections(monkeypatch):
    """改环境段不能影响其它分段。"""
    _with_platform(monkeypatch, "linux")
    sp = P.build_system_prompt(["terminal", "read_file"])
    for marker in ("## 环境信息", "read_file"):
        assert marker in sp, f"缺少分段/工具: {marker}"


def test_no_platform_assumption_leaks(monkeypatch):
    """整个渲染结果里不该有 Windows 专属的硬编码词（非 Windows 时）。"""
    _with_platform(monkeypatch, "linux")
    sp = P.build_system_prompt(["terminal"])
    for bad in ("git-bash", "cygpath", "C:\\\\"):
        assert bad not in sp, f"linux 的 prompt 里出现了 Windows 专有内容: {bad}"


def test_windows_without_bash_reports_cmd(monkeypatch):
    monkeypatch.setattr(P.sys, "platform", "win32")
    monkeypatch.setattr("tools.terminal.available_shells", lambda: {"cmd": "cmd.exe"})
    assert "cmd" in P._describe_os() and "git-bash" not in P._describe_os()
