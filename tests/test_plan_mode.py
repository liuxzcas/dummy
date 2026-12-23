"""独立计划工具的路径隔离、统计、读取和旧文件名保护。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import turn_context as tc  # noqa: E402
from tools.plan import plan_handler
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
    plan_handler("write", content=PLAN)
    assert _files(tmp_path) == [tc.plan_filename(SID)]


@pytest.mark.parametrize("p", ["a/b/c/_plan.md", "_plan.md", "./_plan.md", "cw/_plan.md"])
def test_plan_rejects_model_path(p, tmp_path):
    assert "参数错误" in plan_handler("write", content=PLAN, path=p)
    assert not _files(tmp_path)
    write_file_handler(path=p, content=PLAN)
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
    out = plan_handler("write", content=PLAN)
    assert "2 条读到的" in out, out
    assert "2 条推断" in out, out
    assert "2 个步骤" in out, out


def test_missing_sections_reported():
    """格式缺段:写入照常成功,但要说清缺什么。

    不拒绝写入 —— 直接拒绝会让模型反复重试(arg_guard 那次的教训)。
    """
    out = plan_handler("write", content="## 目标\n随便写写\n")
    assert "已写入计划" in out
    for sec in ("## 读到的", "## 推断", "## 步骤"):
        assert sec in out, f"没提示缺 {sec}"


def test_complete_plan_has_no_warning():
    out = plan_handler("write", content=PLAN)
    assert "缺少" not in out


# ---------------------------------------------------------------
# 读:不需要知道路径
# ---------------------------------------------------------------
def test_read_plan_returns_content():
    plan_handler("write", content=PLAN)
    out = plan_handler("read")
    assert "## 推断" in out
    assert "交付目录取" in out


def test_read_plan_without_path():
    """read_file(plan=True) 不该要求 path。"""
    plan_handler("write", content=PLAN)
    assert "## 目标" in plan_handler("read")   # 不传 path


def test_read_plan_when_none_written():
    out = plan_handler("read")
    assert "还没写计划" in out
    assert 'plan(action="write"' in out, "要告诉模型怎么写"


def test_read_plan_per_session(tmp_path):
    """A 会话写的计划,B 会话读不到 —— 隔离。"""
    plan_handler("write", content=PLAN)
    workspace.set_plan_session("beefbeef0000")
    assert "还没写计划" in plan_handler("read")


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
    plan_handler("write", content=PLAN)
    st = tc.TurnContext(session_id=SID).plan_state()
    assert st is not None, "写进去的计划,机制读不到"
    assert len(st["premises"]) == 4          # 2 条读到 + 2 条推断
    assert len(st["steps"]) == 2
    assert tc.parse_plan_inferences(PLAN) == [
        "交付目录取 D:\\ja\\单片机\\课件",
        "4 课时课需要 schedule 4 张卡",
    ]


# ---------------------------------------------------------------
def test_plan_schema_and_dispatch():
    from tools import create_default_registry
    reg = create_default_registry()
    schemas = {t["function"]["name"]: t["function"]["parameters"] for t in reg.get_tool_definitions()}
    for name in ("write_file", "read_file"):
        assert "plan" not in schemas[name]["properties"]
        assert "参数错误" in reg.dispatch(name, {"plan": True})
    assert reg._missing_required("read_file", {}) == ["path"]
    assert reg._missing_required("plan", {"action": "write"}) == ["content"]
    assert "已写入计划" in reg.dispatch("plan", {"action": "write", "content": PLAN})
    assert "## 目标" in reg.dispatch("plan", {"action": "read"})


def test_plan_read_consent_and_reserved_target(tmp_path):
    from tools import create_default_registry
    from tools.registry import ReadReceipt
    reg = create_default_registry()
    reg.set_confirm_provider(lambda _: "n")
    plan_handler("write", "original")
    result = reg.dispatch("plan", {"action": "read"})
    assert "取消" in result and not isinstance(result, ReadReceipt)
    for args in ({"action": "read", "content": "unexpected"},
                 {"action": "write", "path": "other", "content": "wrong"},
                 {"action": "delete"}):
        assert "参数错误" in reg.dispatch("plan", args)
    result = reg.dispatch("write_file", dict(path="_plan.md", mode="replace",
                                              old_string="original", content="wrong"))
    assert "参数错误" in result
    assert plan_handler("read").endswith("1|original")
    assert _files(tmp_path) == [tc.plan_filename(SID)]
