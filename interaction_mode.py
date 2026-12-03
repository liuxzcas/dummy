"""
interaction_mode.py — 「推断型前提」的处理方式,可在运行时切换

============ 为什么需要这个(2026-12-01 用户定) ============
背景:模型经常把一个未经核实的前提当成既定事实,直接开工。

实测(conversation_20261201_194600.json #240):模型读模板只读了前几段,
判定"模板里没有教学反思栏",然后基于这个错前提设计了一整套方案,
问用户"确认一句方案可以我就开工"。用户没察觉前提是错的,回了
"你的方法更好,先加栏目",于是错误前提被当作确证,烧掉 85 次调用。

关键区别:它**问了**,但问的是"我的方案行不行",不是"我读到的是真的吗"。
推断和事实混在一起,用户看不出哪里可能是错的。

============ 两种处理方式(用户选定 A/B) ============
A = 标注不阻塞:把前提摆出来,直接开工;用户看到不对可以 /p 打断。
    好处:不卡 autopilot,节奏快。
    风险:用户没注意就跑了(Claude Code high 档 / Codex 的风格)。

B = 标注并等待:把前提摆出来,等用户回一句才动。
    好处:错误前提在开工前被拦下。
    风险:打断节奏,autopilot 下需要有人应答。

学术依据(arXiv 2605.07937「Ask Early, Ask Late, Ask Right」):
  · goal 类信息的有效窗口是执行进度 10% 以内,过了 70% 再给反而低于
    "完全不给"(pass@3 0.39 vs 基线 0.40)
  · input 类信息窗口约 50%
  所以"标出来但不等人看"在长任务里可能已经错过窗口 —— 这是 B 存在的理由。

============ 三个修改入口(用户要求) ============
1. 启动参数   --mode=A / --mode=B(见 main.py)
2. 对话中     /mode a|b|status —— 模型那一轮结束后、等用户输入的空档改
3. GUI        未来接 GUI 时调用 set()/subscribe(),不用改本模块

单一线程改模式、GUI 线程读模式,所以用锁保护;变更通过 subscribe
注册的回调通知出去(GUI 据此刷新按钮状态)。
"""

from __future__ import annotations

import threading
from typing import Callable

# 两种模式。取值用小写,输入时大小写不敏感。
MODE_A = "a"   # 标注不阻塞
MODE_B = "b"   # 标注并等待

MODES = (MODE_A, MODE_B)
DEFAULT_MODE = MODE_A          # 默认 A:不改变现有节奏

# 给用户看的说明(命令行 /mode status 和 GUI tooltip 共用)
MODE_LABEL = {
    MODE_A: "A · 标注不阻塞(摆出前提,直接开工,可随时打断)",
    MODE_B: "B · 标注并等待(摆出前提,等你确认才开工)",
}

_lock = threading.RLock()
_mode = DEFAULT_MODE
_listeners: list[Callable[[str], None]] = []


def normalise(raw: str | None) -> str | None:
    """把用户输入('A'/'a'/'--mode=b'/'B')归一化成 'a'/'b';不认识返回 None。"""
    if not raw:
        return None
    s = str(raw).strip().lower()
    if s.startswith("--mode="):
        s = s.split("=", 1)[1]
    s = s.strip().strip("\"'")
    return s if s in MODES else None


def get() -> str:
    with _lock:
        return _mode


def is_blocking() -> bool:
    """当前是否要求"标注并等待"。agent 主循环用这个决定要不要停下来。"""
    return get() == MODE_B


def set(mode: str, *, source: str = "unknown") -> bool:
    """切换模式。返回是否真的变了(同值不算)。

    source 只用于日志/GUI 显示('cli' / 'slash' / 'gui' / 'startup'),
    不参与判断 —— 任何入口都能改,没有优先级之分。
    """
    global _mode
    norm = normalise(mode)
    if norm is None:
        return False
    with _lock:
        if norm == _mode:
            return False
        _mode = norm
        listeners = list(_listeners)
    for cb in listeners:
        try:
            cb(norm)
        except Exception:
            # 订阅者出错不能影响模式切换本身
            pass
    return True


def subscribe(cb: Callable[[str], None]) -> Callable[[], None]:
    """注册模式变更回调,返回取消订阅的函数。

    GUI 侧用法:
        def on_mode(m): button.set_label(m.upper())
        unsubscribe = interaction_mode.subscribe(on_mode)
        button.on_click(lambda: interaction_mode.set("b", source="gui"))
        on_close(unsubscribe)
    """
    with _lock:
        _listeners.append(cb)

    def _unsubscribe() -> None:
        with _lock:
            if cb in _listeners:
                _listeners.remove(cb)

    return _unsubscribe


def label(mode: str | None = None) -> str:
    return MODE_LABEL.get(mode or get(), "(未知模式)")


def describe() -> str:
    return f"{get().upper()} —— {label()}"
