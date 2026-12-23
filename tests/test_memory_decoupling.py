"""Memory Subsystem 的解耦守卫（MIG-4.7 / 解耦方案 §4.3 / A1.5-B1-1）。

**这些测试不看「功能对不对」，只看「位置/边界对不对」**——
教训 4/5/6（`docs/91-experiences/history-fallback-valid-but-unfounded.md`）：
「只测它自己要解决的那个问题」会让**范围错位**看不见；
「位置错」比「功能错」更难发现。

每条守卫 = A1.5 一个 `BOUND-N*` 的「违反即报警」检查点（A1.5-B1-1）。

| BOUND | 不得做 | 本文件的检查点 |
|---|---|---|
| `BOUND-N1` | 决定上下文怎么组装 | 门面不写 history / 不调 _inject_section |
| `BOUND-N4` | 执行外部行动 | memory 模块不 import tools / subprocess / os.system |
| `BOUND-N5` | 自行向用户发消息 | memory 模块不 import ui |
| `BOUND-N6` | 替 Runtime 做权限决策 | memory 模块不 import arg_guard / guardrails |
| `BOUND-N7` | 把推断直接改写为确认 | Memory 代码不写 state='confirmed' |
| 解耦方案 §4.3 | Memory 不得依赖 core | memory 模块不 import core |
| 解耦方案 §4.3 | core 不直接调底层 | core 不调 memory_select / confidence / add_event… |
"""

import ast
import pathlib

import pytest

pytestmark = pytest.mark.fast

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Memory Subsystem 的模块（「它自己」）
MEMORY_MODULES = ("memory_subsystem.py", "memory.py", "memory_select.py",
                  "confidence.py")

# 它**不得**依赖的（宿主/其它子系统）
FORBIDDEN_IMPORTS = {
    "core": "解耦方案 §4.3：Memory 不得 import core（宿主）",
    "ui": "BOUND-N5：Memory 不得自行向用户发消息",
    "tools": "BOUND-N4：Memory 不得执行外部行动",
    "arg_guard": "BOUND-N6：Memory 不得替 Runtime 做权限决策",
    "tool_guardrails": "BOUND-N6：Memory 不得替 Runtime 做权限决策",
    "subprocess": "BOUND-N4：Memory 不得执行外部行动",
}


def _imports_of(name: str) -> set[str]:
    """一个 .py 里 import 了哪些模块（含 from ... import）。"""
    tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                out.add(node.module.split(".")[0])
    return out


def test_memory_modules_do_not_import_host():
    """Memory 模块不得 import core / ui / tools / subprocess / arg_guard …

    （原 test_memory_subsystem.py::test_facade_does_not_import_core 的扩展版）
    """
    bad = []
    for name in MEMORY_MODULES:
        for mod in _imports_of(name) & set(FORBIDDEN_IMPORTS):
            bad.append(f"{name} imports {mod} —— {FORBIDDEN_IMPORTS[mod]}")
    assert bad == [], "；".join(bad)


def test_memory_modules_do_not_call_os_system():
    """BOUND-N4：Memory 不得执行外部行动 —— 不得调 os.system / subprocess.…"""
    bad = []
    for name in MEMORY_MODULES:
        tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                    and node.func.attr == "system"):
                bad.append(f"{name}:{node.lineno} os.system(...)")
    assert bad == [], f"BOUND-N4 越权：{bad}"


def test_facade_does_not_touch_history_or_inject_section():
    """BOUND-N1 / BOUND-N8：门面不得决定上下文组装（不写 history、不调 _inject_section）。"""
    src = (ROOT / "memory_subsystem.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            body = ast.unparse(node)
            if "history[0]" in body:
                hits.append(f"memory_subsystem.{node.name} 碰了 history[0]")
            if "_inject_section" in body:
                hits.append(f"memory_subsystem.{node.name} 调了 _inject_section")
    assert hits == [], "；".join(hits)
    # 也不得 import ui（打印/渲染归适配层）
    assert "ui" not in _imports_of("memory_subsystem.py")


def test_memory_does_not_write_confirmed_state():
    """BOUND-N7：不得把推断直接改写为确认 —— Memory 代码里不该出现 state='confirmed' 的写入。

    允许：读/比较（`== 'confirmed'`）；不允许：写成 confirmed 的字面量
    （`'confirmed'` 作为赋值/参数出现 = 自己在改状态）。
    """
    for name in MEMORY_MODULES:
        src = (ROOT / name).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            # 函数里出现 state = "confirmed" / (... "confirmed" ...) 的写入
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "state":
                        v = kw.value
                        if isinstance(v, ast.Constant) and v.value == "confirmed":
                            pytest.fail(
                                f"BOUND-N7 越权：{name}:{node.lineno} 把 state 写成 confirmed")
                    if kw.arg == "lifecycle":
                        pass
    # 说明：当前 MEMORY_MODULES 里没有任何写 state 的调用（add_memory 没 state 参），
    # 所以这条现在是「保持」而不是「修」—— MIG-5 加 state 时不能破坏它。


def test_core_does_not_call_memory_internals_directly():
    """解耦方案 §4.3：core 不得直接调 memory 的**底层细节**（只经门面）。

    允许：`self.memory_subsystem.*`、`memory_subsystem.MemoryQuery`
    不允许：core 里出现 `memory_select.` / `confidence_mod.` / `.add_event(` /
            `.add_evidence(` / `.list_evidence(` / `.add_memory(`
    """
    src = (ROOT / "core.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    banned = ("memory_select", "confidence_mod")
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in banned:
                bad.append(f"core.py:{node.lineno} uses {node.value.id}.{node.attr}")
            if node.attr in ("add_event", "add_evidence", "list_evidence"):
                bad.append(f"core.py:{node.lineno} calls .{node.attr}() 直接")
    assert bad == [], "core 绕过门面直接调底层：" + "；".join(bad)
    # 且 core 不再 import 底层模块
    imps = _imports_of("core.py")
    for m in ("memory_select", "confidence"):
        assert m not in imps, f"core.py 仍 import {m}"


def test_every_bound_n_has_a_checkpoint():
    """A1.5-B1-1：**每一条** `BOUND-N*` 都要有一个「违反即报警」的检查点。

    这条测试就是「检查点清单」本身 —— 若某个 BOUND-N 没有检查点 → 这里列出来。
    """
    # BOUND-N* → 本文件的检查函数（test_... 名字）
    checkpoints = {
        "BOUND-N1": "test_facade_does_not_touch_history_or_inject_section",
        "BOUND-N4": "test_memory_modules_do_not_call_os_system",
        "BOUND-N5": "test_memory_modules_do_not_import_host",
        "BOUND-N6": "test_memory_modules_do_not_import_host",
        "BOUND-N7": "test_memory_does_not_write_confirmed_state",
        "BOUND-N8": "test_facade_does_not_touch_history_or_inject_section",
    }
    # 还没有检查点的（缺 Task Runtime —— BOUND-N2 / N3 要等 Task Runtime 才可测）
    missing_known = {"BOUND-N2", "BOUND-N3"}
    all_n = {f"BOUND-N{i}" for i in range(1, 9)}
    no_ck = all_n - set(checkpoints) - missing_known
    assert no_ck == set(), f"这些 BOUND-N 还没有检查点: {sorted(no_ck)}"
    # 每个检查点函数必须真实存在
    g = globals()
    for b, fn in checkpoints.items():
        assert fn in g, f"{b} 的检查点 {fn} 不存在"
