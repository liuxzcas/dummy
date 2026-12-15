"""
tests/test_interrupt_prefix.py — 打断指令的等价写法

============ 为什么需要(2026-11-26 用户提出) ============
用户原话:「打断加入一个判断条件:'、p'也算。很多时候因为输入法问题我会
误输入顿号,这个误操作目前无法补救。」

中文输入法下 "/" 常常敲不出来,顿号"、"是同一键位的候选 —— 用户实际打的是
"、p"。意图明确就是要打断,不该因输入法差异被判成普通输入。

这组测试锁两件事:
1. 各种等价写法都算打断(别漏)
2. 普通输入不算打断(别误伤 —— 误伤的后果是用户的话被当成打断吞掉)

判定入口只有 input_source.is_interrupt 一处。
以前 5 个地方各写 startswith("/p"),改一处漏一处
(2026-11-11 就因 peek/consume 不一致踩过"幽灵 /p")。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from input_source import INTERRUPT_PREFIXES, is_interrupt, strip_prefix  # noqa: E402

pytestmark = pytest.mark.fast   # 测试分组见 pytest.ini


# ---------------------------------------------------------------
# 该认的
# ---------------------------------------------------------------
@pytest.mark.parametrize("line", [
    "/p",           # 原写法
    "、p",          # ★ 用户实际会敲的(中文输入法顿号)
    "／p",          # 全角斜杠
    "。p",          # 句号候选
    "/p 停下来",     # 带提示词
    "、p 别做了",    # ★ 带提示词
    "  /p  ",       # 前后空格
])
def test_recognized_as_interrupt(line):
    assert is_interrupt(line), f"{line!r} 应被识别为打断"


# ---------------------------------------------------------------
# 不该认的(误伤会吞掉用户的话)
# ---------------------------------------------------------------
@pytest.mark.parametrize("line", [
    "",             # 空
    "hello",        # 普通输入
    "、",           # 只有顿号
    "p",            # 没有前缀
    "/",            # 只有斜杠
    "  ",           # 空白
])
def test_not_interrupt(line):
    assert not is_interrupt(line), f"{line!r} 不该被当成打断"


def test_prefix_matching_is_intentional():
    """已知取舍:以 /p 开头的任何东西都算打断(不看后面写了什么)。

    为什么接受:用户敲 /p 的意图就是停,后面写什么都无所谓;
    严格匹配(要求 /p 后面是空或空格)反而会让"/p立即停"这种输入失效。
    """
    assert is_interrupt("/print")
    assert is_interrupt("/please stop")


def test_uppercase_currently_not_supported():
    """大写 /P 目前不算 —— 如实记录现状,不假装支持。"""
    assert not is_interrupt("/P")
    assert not is_interrupt("、P")


# ---------------------------------------------------------------
# strip_prefix 与判定保持一致
# ---------------------------------------------------------------
@pytest.mark.parametrize("line,expected", [
    ("/p", ""),
    ("、p", ""),
    ("、p 别做了", "别做了"),
    ("/p 停下来", "停下来"),
    ("/p别做了", "别做了"),        # 无空格也要正确剥离
    ("、p别做了", "别做了"),
    ("hello", "hello"),           # 不是打断 → 原样返回
])
def test_strip_prefix(line, expected):
    assert strip_prefix(line) == expected


def test_judge_and_strip_agree():
    """判定为打断的行,strip_prefix 必须能剥掉前缀。

    以前 strip_prefix 写死 s[2:],只对 "/p" 正确;
    加了"、p"之后仍切 2 个字符也碰巧对,但加"／p"(双字节)就会错 ——
    这条测试防的就是那种错。
    """
    for p in INTERRUPT_PREFIXES:
        line = p + " 做点别的"
        assert is_interrupt(line), p
        assert strip_prefix(line) == "做点别的", f"{p!r} 剥离错误"


def test_all_prefixes_are_two_chars():
    """当前所有写法都是 2 字符 —— 若将来加 1 字符或 3 字符的,要复检 strip 逻辑。

    这条不是教条,是提醒:前缀长度一旦不齐,任何"切前 N 个字符"的实现都会错,
    必须走 startswith+切片(现在就是这么写的)。
    """
    for p in INTERRUPT_PREFIXES:
        assert len(p) == 2, f"{p!r} 长度为 {len(p)},请确认 strip_prefix 仍正确"


def test_interrupt_listener_pause_noop_without_msvcrt(monkeypatch):
    """禁用监听或非 Windows 平台时，pause() 必须立即返回而不是空等 0.5s。"""
    import time
    from core import _InterruptListener

    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    listener = _InterruptListener()
    t0 = time.monotonic()
    listener.pause(timeout=0.5)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.1, f"pause() 空等了 {elapsed:.3f}s"


def test_apply_backspace_does_not_cross_newline(monkeypatch):
    """退格只能删当前未提交行，不能跨 \\n 删掉上一行已提交内容。"""
    from core import _InterruptListener, _apply_backspace

    assert _apply_backspace("/p\n") == "/p\n"
    assert _apply_backspace("") == ""
    assert _apply_backspace("/p\nab") == "/p\na"
    assert _apply_backspace("/p\na") == "/p\n"

    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    listener = _InterruptListener()
    listener._buffer = _apply_backspace("/p\n")
    assert listener.take_line() == "/p"


def test_poll_loop_backspace_uses_apply_backspace_guard(monkeypatch):
    """直接驱动 _poll_loop() 退格分支，锁住 _poll_loop 不会退化成 buffer[:-1]。"""
    from core import _InterruptListener

    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    listener = _InterruptListener()
    listener._buffer = "/p\n"

    class FakeMsvcrt:
        def __init__(self):
            self.keys = [chr(8)]

        def kbhit(self):
            if self.keys:
                return True
            listener._stop = True
            return False

        def getwch(self):
            return self.keys.pop(0)

    listener._msvcrt = FakeMsvcrt()
    listener._poll_loop()
    assert listener._buffer == "/p\n"
    assert listener.take_line() == "/p"
