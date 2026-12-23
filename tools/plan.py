"""当前计划的独立读写入口。"""
import os
import hashlib

import turn_context
import workspace
from .read_file import read_file_handler
from .registry import FileReceipt, check_before_action

_PLAN_SECTIONS = ("## 目标", "## 读到的", "## 推断", "## 步骤")


def plan_target():
    return turn_context.plan_path(workspace._plan_session_id())


def plan_handler(action, content=None, _confirm=None, **extra):
    """计划只使用当前会话或任务的路径。"""
    if extra:
        return "[参数错误] plan 只接受 action 和写入时的 content，不接受路径。"
    if action == "read":
        if content is not None:
            return "[参数错误] plan 读取不能提供 content。"
        target = plan_target()
        if not os.path.exists(target):
            return '[本会话还没写计划] 需要写时用 plan(action="write", content=...)。'
        return read_file_handler(target, _confirm=_confirm)
    if action != "write" or not isinstance(content, str):
        return "[参数错误] plan 的 action 应为 read 或 write，写入需要字符串 content。"
    target = plan_target()
    text = content
    raw = text.encode("utf-8")

    try:
        check_before_action()
        os.makedirs(os.path.dirname(target), exist_ok=True)
        existed = os.path.lexists(target)
        with open(target, "wb") as f:
            f.write(raw)
    except OSError as e:
        return f"[错误] 计划写入失败: {type(e).__name__}: {e}"

    # 统计:让模型看到"写进去了什么",不用自己再读一遍
    premises = turn_context.parse_plan_premises(text)
    read_n = len([p for p in premises if p.startswith("[读到]")])
    infer_n = len([p for p in premises if p.startswith("[推断]")])
    steps = turn_context.parse_plan_steps(text)

    missing = [s for s in _PLAN_SECTIONS if s not in text]
    head = (f"已写入计划: {os.path.basename(target)}"
            f"({read_n} 条读到的、{infer_n} 条推断、{len(steps)} 个步骤)")
    if missing:
        head = (f"{head}\n[提示] 计划里缺少 {' / '.join(missing)} 段 —— "
                "格式不完整时,收尾的「计划对照」和开工前的推断提示都会失效。"
                "建议按 ## 目标 / ## 读到的 / ## 推断 / ## 步骤 重写。")
    return FileReceipt(head, target, existed, version=hashlib.sha256(raw).hexdigest())
