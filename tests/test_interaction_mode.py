"""
tests/test_interaction_mode.py — 交互模式开关(A=标注不阻塞 / B=标注并等待)

============ 为什么需要(2026-12-01 用户定) ============
问题:模型把未经核实的前提当既定事实,直接开工。实测一次烧掉 85 次调用
(conversation_20261201_194600.json #240 → 用户发火才纠正)。

两种处理方式:
  A 标注不阻塞 —— 摆出前提直接干,用户可 /p 打断
  B 标注并等待 —— 摆出前提,等用户确认才开工

============ 用户对入口的硬性要求 ============
1. 启动时用命令行参数选
2. **未来 GUI 要能随时改**(按钮/下拉框都行)—— 所以要有 subscribe 机制
3. **对话中要能改**(模型上一轮结束、等用户回答的空档)

本文件锁这三条入口,以及"同一份状态被一处改、另一处立刻看到"。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import interaction_mode as M  # noqa: E402

pytestmark = pytest.mark.fast   # 测试分组见 pytest.ini


@pytest.fixture(autouse=True)
def _reset():
    """每个用例前后回到默认值 —— 模块级全局状态必须隔离。"""
    M.set(M.DEFAULT_MODE, source="test-reset")
    yield
    M.set(M.DEFAULT_MODE, source="test-reset")


# ---------------------------------------------------------------
# 输入归一化
# ---------------------------------------------------------------
@pytest.mark.parametrize("raw,expect", [
    ("a", "a"), ("A", "a"), (" a ", "a"),
    ("b", "b"), ("B", "b"),
    ("--mode=a", "a"), ("--mode=B", "b"),
])
def test_normalise_accepts(raw, expect):
    assert M.normalise(raw) == expect


@pytest.mark.parametrize("raw", ["", None, "c", "ab", "--mode=z", "--mode=", " ", "a b"])
def test_normalise_rejects(raw):
    assert M.normalise(raw) is None


# ---------------------------------------------------------------
# 入口 1: 启动参数
# ---------------------------------------------------------------
def test_startup_switch():
    assert M.set("--mode=b", source="startup") is True
    assert M.get() == "b"


def test_startup_bad_value_keeps_default():
    assert M.set("--mode=z", source="startup") is False
    assert M.get() == M.DEFAULT_MODE


# ---------------------------------------------------------------
# 入口 2: 对话中 /mode
# ---------------------------------------------------------------
def test_slash_switch():
    assert M.set("b", source="slash") is True
    assert M.get() == "b"
    assert M.set("a", source="slash") is True
    assert M.get() == "a"


def test_same_value_is_not_a_change():
    """重复设同值返回 False —— 否则 GUI 每帧刷新都会触发回调风暴。"""
    M.set("a", source="slash")
    assert M.set("a", source="slash") is False


# ---------------------------------------------------------------
# 入口 3: GUI
# ---------------------------------------------------------------
def test_gui_subscriber_notified():
    """**核心**:GUI 订阅后,任何入口改模式都要能被通知到。

    用户要求"未来引入 GUI 后为 GUI 留一个接口,供 GUI 的按钮、
    下拉栏或其他操作方式随时修改",所以双向都要通:
    改 → 通知;GUI 改 → 别人也看得到。
    """
    seen = []
    unsub = M.subscribe(lambda m: seen.append(m))
    try:
        M.set("b", source="slash")     # 对话中改
        M.set("a", source="gui")       # GUI 改
    finally:
        unsub()
    assert seen == ["b", "a"], seen


def test_unsubscribe_stops_notifications():
    seen = []
    unsub = M.subscribe(lambda m: seen.append(m))
    M.set("b")
    unsub()
    M.set("a")
    assert seen == ["b"], seen


def test_subscriber_exception_does_not_break_switch():
    """GUI 回调抛异常不能导致模式切换失败。"""
    def boom(_):
        raise RuntimeError("GUI 崩了")
    unsub = M.subscribe(boom)
    try:
        assert M.set("b") is True
        assert M.get() == "b"
    finally:
        unsub()


def test_multiple_subscribers():
    a, b = [], []
    u1 = M.subscribe(lambda m: a.append(m))
    u2 = M.subscribe(lambda m: b.append(m))
    try:
        M.set("b")
    finally:
        u1(); u2()
    assert a == ["b"] and b == ["b"]


# ---------------------------------------------------------------
# 消费方(agent)读到的语义
# ---------------------------------------------------------------
def test_is_blocking_follows_mode():
    M.set("a")
    assert M.is_blocking() is False
    M.set("b")
    assert M.is_blocking() is True


def test_label_and_describe():
    M.set("b")
    assert "标注并等待" in M.label()
    assert M.get().upper() in M.describe()


def test_default_is_non_blocking():
    """默认 A —— 不改变现有节奏,老用户升级后行为不变。"""
    assert M.DEFAULT_MODE == "a"
    assert M.is_blocking() is False


# ---------------------------------------------------------------
# set() 的返回值不能当"合法性"用(2026-12-02 实测踩到)
# ---------------------------------------------------------------
def test_set_false_means_unchanged_not_invalid():
    """**回归锁**:set() 返回 False 只表示"值没变",不是"输入非法"。

    实测 bug:`/mode a` 在已经是 A 时报"无效模式: a" ——
    因为调用方用 `if set(...)` 判断合法性,把"没变化"当成了"无效"。
    调用方必须先 normalise() 判合法,再看 set() 的返回值。
    """
    M.set("a", source="test")
    # 合法但没变化 → False
    assert M.set("a", source="test") is False
    assert M.normalise("a") == "a"      # 但它确实是合法的


@pytest.mark.parametrize("same", ["a", "A", " a ", "--mode=a"])
def test_same_value_any_spelling(same):
    """同一个值的各种写法都应识别为"没变化",而不是"无效"。"""
    M.set("a", source="test")
    assert M.normalise(same) == "a"
    assert M.set(same, source="test") is False


def test_invalid_is_separable_from_unchanged():
    """非法输入和"没变化"必须能区分开 —— 前者 normalise 返回 None。"""
    M.set("a", source="test")
    assert M.normalise("x") is None        # 非法
    assert M.normalise("a") == "a"         # 合法
