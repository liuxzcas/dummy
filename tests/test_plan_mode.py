"""
tests/test_plan_mode.py — write_file/read_file 的 plan 模式(2026-12-02 用户定)

============ 为什么要有这个 ============
用户原话:「我们让模型写计划或者读计划,规矩是比较清晰和固定的,所以我们的
目标是尽可能不要让模型自己发挥出计划内容本身以外的事情。」

原状:计划的三个自由度全交给模型 —— 放哪、叫什么、什么格式。
三个都是隐式约定,任一条被打破机制就静默失效。

实测(logs/conversation_20261202_211215.json #80):模型把工作副本放在
garage/cw 下,计划也跟着写成 `cw/_plan.md`。而重定向只认恰好 `_plan.md`
的路径 → 计划没隔离、检查点一次都没触发、收尾回显也没有。全程静默。

plan=True 收掉前两个自由度:
  · 落在哪个文件  → 工具决定(garage 根下的 _plan_<sid8>.md)
  · 文件名        → 固定
只给模型留"写什么内容"。

============ 保险丝 ============
path 的文件名是 _plan.md 时,即使没传 plan=True 也按计划处理 ——
模型忘传参数不会导致机制失效。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import turn_context as tc  # noqa: E402
import workspace  # noqa: E402
from tools.read_file import read_file_handler  # noqa: E402
from tools.write_file import write_file_handler  # noqa: E402

pytestmark = pytest.mark.fast

SID = "c7a766cf2f0d4da0"

PLAN = """## 目标
为第 20-26 次课做课件

## 读到的
- 技能有 deck.py / render.py（来源：skills/courseware-ppt-generator）
- 第20-26课课时数 2/4/2/4/2/4/2（来源：教案 docx）

## 推断
- 交付目录取 D:\\ja\\单片机\\课件
- 4 课时课需要 schedule 4 张卡

## 步骤
1. [判据: 命令: validate.py 通过] 修 render.py
2. [判据: 计数: 7 个 pptx] 逐课生成
"""


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "ensure", lambda: str(tmp_path))
    monkeypatch.setattr(workspace, "GARAGE_DIR", str(tmp_path))
    workspace.set_plan_session(SID)
    yield
    workspace.set_plan_session(None)


def _files(tmp) -> list[str]:
    return sorted(os.path.relpath(os.path.join(d, f), str(tmp))
                  for d, _, fs in os.walk(str(tmp)) for f in fs)


# ---------------------------------------------------------------
# 写:路径与文件名由工具决定
# ---------------------------------------------------------------
def test_plan_written_to_session_file(tmp_path):
    write_file_handler(path="_plan.md", content=PLAN, plan=True)
    assert _files(tmp_path) == [tc.plan_filename(SID)]


def test_plan_ignores_directory_part(tmp_path):
    """**核心回归**:模型写 cw/_plan.md,也要落到 garage 根。

    实测就是这条没覆盖 —— 模型在 garage/cw 下建工作副本,计划写进 cw/,
    而当时的重定向只认恰好 "_plan.md"。结果计划没按会话隔离,
    检查点读不到,整条机制静默失效。
    """
    write_file_handler(path="cw/_plan.md", content=PLAN, plan=True)
    assert _files(tmp_path) == [tc.plan_filename(SID)], "计划不该落进子目录"


@pytest.mark.parametrize("p", ["a/b/c/_plan.md", "_plan.md", "./_plan.md"])
def test_plan_path_spellings(p, tmp_path):
    write_file_handler(path=p, content=PLAN, plan=True)
    assert _files(tmp_path) == [tc.plan_filename(SID)]


def test_fuse_without_plan_flag(tmp_path):
    """**保险丝**:忘传 plan=True,文件名是 _plan.md 也按计划处理。"""
    write_file_handler(path="cw/_plan.md", content=PLAN)   # 没传 plan
    assert _files(tmp_path) == [tc.plan_filename(SID)]


def test_normal_file_untouched(tmp_path):
    """普通文件不受这机制影响。"""
    write_file_handler(path="note.txt", content="普通内容")
    assert _files(tmp_path) == ["note.txt"]


@pytest.mark.parametrize("p", ["my_plan.md", "_plan.md.bak", "plan.md", "_plan2.md"])
def test_similar_names_are_not_plans(p, tmp_path):
    """只有文件名恰好 _plan.md 才算计划。"""
    write_file_handler(path=p, content="x")
    assert _files(tmp_path) == [p]


# ---------------------------------------------------------------
# 写:返回里报告统计与缺段
# ---------------------------------------------------------------
def test_return_reports_counts():
    out = write_file_handler(path="_plan.md", content=PLAN, plan=True)
    assert "2 条读到的" in out, out
    assert "2 条推断" in out, out
    assert "2 个步骤" in out, out


def test_missing_sections_reported():
    """格式缺段:写入照常成功,但要说清缺什么。

    不拒绝写入 —— 直接拒绝会让模型反复重试(arg_guard 那次的教训)。
    """
    out = write_file_handler(path="_plan.md", content="## 目标\n随便写写\n", plan=True)
    assert "已写入计划" in out
    for sec in ("## 读到的", "## 推断", "## 步骤"):
        assert sec in out, f"没提示缺 {sec}"


def test_complete_plan_has_no_warning():
    out = write_file_handler(path="_plan.md", content=PLAN, plan=True)
    assert "缺少" not in out


# ---------------------------------------------------------------
# 读:不需要知道路径
# ---------------------------------------------------------------
def test_read_plan_returns_content():
    write_file_handler(path="_plan.md", content=PLAN, plan=True)
    out = read_file_handler(plan=True)
    assert "## 推断" in out
    assert "交付目录取" in out


def test_read_plan_without_path():
    """read_file(plan=True) 不该要求 path。"""
    write_file_handler(path="_plan.md", content=PLAN, plan=True)
    assert "## 目标" in read_file_handler(plan=True)   # 不传 path


def test_read_plan_when_none_written():
    out = read_file_handler(plan=True)
    assert "还没写计划" in out
    assert "write_file" in out, "要告诉模型怎么写"


def test_read_plan_per_session(tmp_path):
    """A 会话写的计划,B 会话读不到 —— 隔离。"""
    write_file_handler(path="_plan.md", content=PLAN, plan=True)
    workspace.set_plan_session("beefbeef0000")
    assert "还没写计划" in read_file_handler(plan=True)


def test_read_file_without_path_or_plan():
    """两个都不给要明确报错,不能静默返回空。"""
    out = read_file_handler()
    assert "缺少 path" in out


# ---------------------------------------------------------------
# 读写两侧用同一份定位规则
# ---------------------------------------------------------------
def test_write_then_mechanism_reads_it(tmp_path):
    """写进去的计划,检查点和回显必须能读到。

    这正是上次断掉的环节:写认 cw/_plan.md、读只查根目录,两边规则分叉。
    现在两边都走 turn_context.plan_path()。
    """
    write_file_handler(path="cw/_plan.md", content=PLAN, plan=True)
    st = tc.TurnContext(session_id=SID).plan_state()
    assert st is not None, "写进去的计划,机制读不到"
    assert len(st["premises"]) == 4          # 2 条读到 + 2 条推断
    assert len(st["steps"]) == 2
    assert tc.parse_plan_inferences(PLAN) == [
        "交付目录取 D:\\ja\\单片机\\课件",
        "4 课时课需要 schedule 4 张卡",
    ]


# ---------------------------------------------------------------
# arg_guard 对 read_file(plan=true) 放行 path(2026-12-02)
# ---------------------------------------------------------------
def test_registry_allows_read_plan_without_path(monkeypatch, tmp_path):
    """**回归锁**:read_file(plan=true) 不带 path 不能被"缺少必填参数"拦下。

    path 在 schema 里是 required(普通读文件要靠它拦漏参),
    但 plan=true 时路径由 turn_context 决定,模型给不给都行。
    不特判的话,模型调 read_file(plan=true) 会收到
    "缺少必填参数: path",而这恰恰是我们教它这么写的。
    """
    from tools import create_default_registry
    monkeypatch.setattr(workspace, "ensure", lambda: str(tmp_path))
    monkeypatch.setattr(workspace, "GARAGE_DIR", str(tmp_path))
    reg = create_default_registry()

    assert reg._missing_required("read_file", {"plan": True}) == []
    # 不带 plan 时,path 仍然是必填
    assert reg._missing_required("read_file", {}) == ["path"]
