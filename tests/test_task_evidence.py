"""M5: what reaches the actual request, what survives resume, what remains unknown."""
import json
from unittest.mock import Mock

import pytest
import core
from conftest import ScriptedLLM
from memory import MemoryExtractor
from session_store import SessionStore
from tools import create_default_registry
from turn_context import TurnContext

pytestmark = pytest.mark.core


def make(tmp_path, monkeypatch, script=()):
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    a = core.DummyAgent(ScriptedLLM(script), create_default_registry(),
                        session_store=SessionStore(str(tmp_path / "test.db")))
    a.autopilot = True
    a.memory_extractor.log_path = str(tmp_path / "memory.jsonl")
    return a


def test_scope_and_file_receipts_through_resume(tmp_path, monkeypatch):
    path = str(tmp_path / "report.txt")
    a = make(tmp_path, monkeypatch, [("write_file", {"path": path, "content": "one"})])
    a.chat("生成报告")
    sid = a.current_session_id
    a.session_store.release_session_lock(sid, a._session_owner)
    b = make(tmp_path, monkeypatch, [("write_file", {"mode": "replace", "path": path, "old_string": "one",
                                                   "content": "two"})])
    assert b.resume_session(sid)
    b.chat("更新报告")
    b.session_store.add_memory("other", "项目文件修改 教案课时 unrelated")
    b.memory_extractor.expand_query = Mock(return_value=["项目文件"])
    b.chat("你没有改动什么项目文件吧？")
    b.memory_extractor.expand_query.assert_not_called()
    request = next(m for m in b.llm.seen_messages if any(
        str(x["content"]).endswith("你没有改动什么项目文件吧？") for x in m))
    assert "unrelated" not in str(request)
    evidence = request[-1]["content"]
    assert "创建" in evidence and "改写" in evidence and "恢复前" in evidence
    assert "report.txt" in evidence and "report.txt" not in request[0]["content"]
    assert all("_meta" not in m for m in request)


def test_failed_write_is_not_a_change():
    t = TurnContext()
    for result in ["[错误] 编码", "[跳过] 文件内容无变化", "[用户拒绝] 已取消"]:
        t.note_tool_result("write_file", {"path": "a.txt"}, result)
    assert not t.changed and len(t.runs) == 3


def test_tail_qualifier_is_available_and_preserved(tmp_path):
    store = SessionStore(str(tmp_path / "test.db"))
    model = Mock()
    model.chat.return_value.content = json.dumps([{"fact": "Only in 2025"}])
    ext = MemoryExtractor(model, store, str(tmp_path / "log"))
    answer = "x" * 7000 + "Only in 2025"
    ext.extract_from_history([{"role": "user", "content": "why"},
                              {"role": "assistant", "content": answer}], "s")
    sent = model.chat.call_args.kwargs["messages"][-1]["content"]
    assert "Only in 2025" in sent and len(sent) < len(answer)
    with store._connect() as conn:
        assert answer in conn.execute("SELECT content FROM events").fetchone()[0]


def test_syntax_check_is_bound_to_commit(tmp_path, monkeypatch):
    path = str(tmp_path / "program.py")
    a = make(tmp_path, monkeypatch, [
        ("write_file", {"path": path, "content": "a=1"}),
        ("write_file", {"mode": "replace", "path": path, "old_string": "a=1", "content": "a=2",
                       "verify": False})])
    a.chat("生成并修订程序")
    report = a.activity_report()
    assert "语法检查通过（此后已改写）" in report
    assert "改写，未验证" in report
    assert (tmp_path / "program.py").read_text() == "a=2"


def test_general_and_personal_question_use_different_sources(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    store = a.session_store
    store.add_memory("other", "报表格式默认横排", source="user_said")
    a.memory_extractor.expand_query = Mock(return_value=["报表格式"])
    a.chat("以前的报表格式")
    assert any("报表格式默认横排" in str(ms) and "以前的报表格式" in str(ms[-1])
               for ms in a.llm.seen_messages if len(ms) > 1 and "可用工具" in ms[0]["content"])
    a.llm.seen_messages.clear()
    a.memory_extractor.expand_query.reset_mock()
    a.chat("解释一下均值和中位数")
    a.memory_extractor.expand_query.assert_not_called()
    main = next(ms for ms in a.llm.seen_messages if ms[-1].get("content") == "解释一下均值和中位数")
    assert "报表格式默认横排" not in str(main)
    assert "相关历史记录:" not in str(main)


def test_temporary_exception_cannot_overwrite_preference(tmp_path):
    store = SessionStore(str(tmp_path / "test.db"))
    mid = store.add_memory("before", "默认横排", semantic_type="preference")
    model = Mock()
    model.chat.return_value.content = json.dumps([dict(
        fact="以后都竖排", source="user_said", semantic_type="preference", replace_id=mid)])
    ext = MemoryExtractor(model, store, str(tmp_path / "log"))
    assert ext.extract_from_history([{"role": "user", "content": "这次用竖排",
                                      "_meta": {"temporary": True}}], "s") == (0, 0)
    assert store.list_memories()[0]["fact"] == "默认横排"


def test_real_plan_feedback_keeps_original_goal_and_excludes_wrappers(tmp_path):
    store = SessionStore(str(tmp_path / "test.db"))
    model = Mock()
    model.chat.return_value.content = json.dumps([{"fact": "改用乙名单", "source": "user_said"}])
    ext = MemoryExtractor(model, store, str(tmp_path / "log"))
    history = [{"role": "user", "content": "旧任务", "_meta": {"turn": "t0"}},
               {"role": "user", "content": "生成报告", "_meta": {"turn": "t1"}},
               {"role": "user", "content": "预算提醒", "_meta": {"synthetic": "budget"}},
               {"role": "user", "content": "内部包装", "_meta": {"turn": "t1",
                "synthetic": "plan_gate", "user_text": "改用乙名单"}}]
    ext.extract_from_history(history, "s")
    assert model.chat.call_args.kwargs["messages"][-1]["content"] == "用户: 生成报告\n用户: 改用乙名单"


@pytest.mark.parametrize("count", [0, 1, 2])
def test_references_require_one_observed_source(tmp_path, count):
    store = SessionStore(str(tmp_path / "test.db"))
    model = Mock()
    model.chat.return_value.content = json.dumps([{"fact": "样本量 1234 rows"}])
    ext = MemoryExtractor(model, store, str(tmp_path / "log"))
    history = [{"role": "user", "content": "汇总数据"}]
    for i in range(count):
        history.append({"role": "tool", "tool_call_id": str(i), "content": "1234 rows",
                        "_meta": {"observation": {"attempt": f"run{i}"}}})
    history.append({"role": "assistant", "content": "统计有 1234 rows"})
    ext.extract_from_history(history, "s")
    evidence, = store.list_evidence(store.list_memories()[0]["id"])
    assert evidence["kind"] == ("indirect" if count == 1 else "inferred")
    if count == 1:
        with store._connect() as conn:
            assert conn.execute("SELECT source FROM events").fetchone() == ("run0",)


@pytest.mark.parametrize("changed", [(), ("data.csv",), ("filter.txt",), ("data.csv", "filter.txt")])
def test_observed_input_versions_are_independent(tmp_path, monkeypatch, changed):
    files = ["data.csv", "filter.txt"]
    for name in files:
        (tmp_path / name).write_text("old", encoding="utf8")
    script = [("read_file", {"path": str(tmp_path / name)}) for name in files]
    a = make(tmp_path, monkeypatch, script)
    a.chat("读取数据与条件")
    for name in changed:
        (tmp_path / name).write_text("new", encoding="utf8")
    a.llm = ScriptedLLM(script)
    a.chat("再次读取")
    report = a.activity_report()
    assert report.count("后续读取内容不同") == len(changed)
    assert "不能断言单一原因" in report
    assert "old" not in report and "new" not in report


def test_summary_only_does_not_invent_receipts():
    import task_context
    report = task_context.describe_activity([
        {"role": "system", "content": "摘要：似乎提交成功"},
        {"role": "assistant", "tool_calls": [{"id": "old"}]},
        {"role": "tool", "content": "未核实的旧输出"}], "run")
    assert "没有可定位" in report and "提交成功" not in report


def test_folded_output_is_not_quoted_as_original(tmp_path):
    store = SessionStore(str(tmp_path / "test.db"))
    model = Mock()
    model.chat.return_value.content = json.dumps([{"fact": "样本量 1234 rows",
                                                    "tool_quote": "1234 rows"}])
    ext = MemoryExtractor(model, store, str(tmp_path / "log"))
    ext.extract_from_history([
        {"role": "user", "content": [{"type": "text", "text": "数据"},
                                    {"type": "image_url", "image_url": "private-data"}]},
        {"role": "tool", "tool_call_id": "r", "content": "1234 rows\n...[ToolResult 已截断]"},
        {"role": "assistant", "content": "统计有 1234 rows"}], "s")
    evidence, = store.list_evidence(store.list_memories()[0]["id"])
    assert evidence["kind"] == "inferred"
    with store._connect() as conn:
        assert "private-data" not in conn.execute("SELECT content FROM events").fetchone()[0]


def test_branch_check_retained_without_plan():
    t = TurnContext()
    t.note_tool_result("terminal", {"command": "git branch --show-current"}, "feat/branch")
    for i in range(20):
        t.note_tool_result("terminal", {"command": "echo test"}, "ok")
    ctx = t.build_stop_context()
    assert "feat/branch" in ctx and "未提交改动" in ctx and "实际受测对象" in ctx


def test_legacy_pairing_never_invents_creation_or_run_boundary():
    import task_context
    call = {"id": "id1", "function": {"name": "write_file",
                                       "arguments": json.dumps({"path": "report.txt"})}}
    history = [{"role": "assistant", "tool_calls": [call]},
               {"role": "tool", "tool_call_id": "id1", "content": "追加成功: report.txt (12 行)"}]
    report = task_context.describe_activity(history, "new")
    assert "追加成功" in report and "运行段未知" in report and "创建归属未知" in report
    history[1]["tool_call_id"] = "different"
    assert "追加成功" not in task_context.describe_activity(history, "new")
