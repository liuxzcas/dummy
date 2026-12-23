"""MIG-6.1 跨流程验收。只替换模型响应，走实际门面和命令入口。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from main import delete_session_command, handle_memories_command
from memory import MemoryExtractor
from memory_subsystem import MemoryQuery, MemorySubsystem
from session_store import SessionStore

pytestmark = pytest.mark.core


@pytest.fixture
def store(tmp_path):
    return SessionStore(str(tmp_path / "governance.db"))


def ingest(store, text, *facts, sid="session"):
    model = Mock()
    model.chat.return_value.content = json.dumps(facts)
    extractor = MemoryExtractor(model, store, str(store.db_path) + ".log")
    return MemorySubsystem(store, extractor).ingest([{"role": "user", "content": text}], sid)


def claim(fact, mid=None, source="user_said"):
    return dict(fact=fact, source=source, replace_id=mid)


@pytest.mark.parametrize("text", ["Hello", "I do not prefer Python", "I prefer Python?"])
def test_claim_without_direct_support(store, text):
    assert ingest(store, text, claim("I prefer Python")) == (1, 0)
    m, = store.list_memories()
    ev, = store.list_evidence(m["id"])
    assert (m["state"], ev["kind"]) == ("inferred", "inferred")
    assert ev["snippet"] in text


def test_question_and_unknown_target_cannot_create_confirmation(store):
    assert ingest(store, "Python?", claim("Python?")) == (1, 0)
    assert store.list_memories()[0]["state"] == "inferred"
    assert ingest(store, "Rust", claim("Rust", 9999)) == (0, 0)
    assert len(store.list_memories()) == 1


def test_reject_then_replace_and_retrieve(store):
    assert ingest(store, "I prefer Python", claim("I prefer Python")) == (1, 0)
    m, = store.list_memories()
    mid = m["id"]
    assert m["state"] == "confirmed"
    original = store.list_evidence(mid)
    assert original[0]["kind"] == "direct"
    for candidate in [claim("Rust", mid, "model_inferred"), claim("Rust", mid)]:
        assert ingest(store, "Hello", candidate) == (0, 0)
        assert store.list_evidence(mid) == original
        assert store.list_memories() == [m]
        assert len(store.list_versions(mid)) == 1
    assert ingest(store, "I prefer Golang", claim("I prefer Golang", mid)) == (1, 1)
    assert len(store.list_evidence(mid)) == 2
    c, = MemorySubsystem(store).retrieve(MemoryQuery("Golang"))["sel"].picked
    ev, = c.evidence
    assert ev["version_id"] == store.current_version_id(mid)
    assert ev["snippet"] == c.fact == "I prefer Golang"


@pytest.mark.parametrize("action,expected", [("archive", "archived"), ("evict", "evicted")])
def test_governance_survives_extraction(store, action, expected):
    mid = store.add_memory("s", "Python", priority="P0")
    assert getattr(store, "govern_" + action)(mid)
    sent = []
    def respond(**kwargs):
        sent.append(kwargs["messages"])
        return SimpleNamespace(content=json.dumps([claim("Golang", mid)]))
    extractor = MemoryExtractor(SimpleNamespace(chat=respond), store, str(store.db_path) + ".log")
    assert MemorySubsystem(store, extractor).ingest([
        {"role": "user", "content": "Golang"}], "session") == (1, 1)
    assert sent and "Python" not in str(sent)
    m, = store.list_memories()
    assert (m["priority"], m["lifecycle"]) == ("P0", expected)
    assert not MemorySubsystem(store).retrieve(MemoryQuery("Golang"))["sel"].picked
    assert not store.govern_forget(mid)
    assert not store.delete_memory(mid)
    assert "P0" in handle_memories_command(f"/memories del {mid}", store)[0]
    assert store.restore_memory(mid)
    assert [a["action"] for a in store.list_governance_actions(mid)] == [action, "restore"]


@pytest.mark.parametrize("status", ["invalid", "historical", "active", "pending"])
def test_illegal_restore_has_no_side_effects(store, status):
    mid = store.add_memory("s", "Python", lifecycle=status)
    assert not store.restore_memory(mid)
    if status != "active":
        assert not store.govern_archive(mid)
    assert store.list_memories()[0]["lifecycle"] == status
    assert not store.list_governance_actions(mid)


@pytest.mark.parametrize("session", [True, False])
def test_cli_forget_cleans_versions_evidence_and_search(store, session):
    sid = store.create_session()
    ingest(store, "Python", claim("Python"), sid=sid)
    m, = store.list_memories()
    mid = m["id"]
    assert store.list_evidence(mid) and store.search("Python", source="memory")
    if session:
        agent = SimpleNamespace(current_session_id=sid, session_store=store, reset=Mock())
        delete_session_command(agent, sid)
        agent.reset.assert_called_once()
    else:
        handle_memories_command(f"/memories del {mid}", store)
    assert not store.list_memories() and not store.list_versions(mid)
    assert not store.list_evidence(mid) and not store.search("Python", source="memory")
    audit, = store.list_governance_actions(mid)
    assert audit["action"] == "forget" and audit["actor"] == "user"


def test_session_with_p0_rollback_and_no_reset(store):
    sid = store.create_session()
    store.save_history(sid, [{"role": "user", "content": "Hello"}])
    ingest(store, "Python", claim("Python"), sid=sid)
    store.add_memory(sid, "Rust", priority="P0")
    before = store.list_memories()
    agent = SimpleNamespace(current_session_id=sid, session_store=store, reset=Mock())
    assert "P0" in delete_session_command(agent, sid)[0]
    agent.reset.assert_not_called()
    assert store.load_history(sid) and store.list_memories() == before
    assert not store.list_governance_actions()
    assert store.list_evidence(before[-1]["id"])


def test_evidence_failure_rolls_back_batch(store, monkeypatch):
    mid = store.add_memory("s", "Python")
    before = store.list_memories()
    original = store.add_evidence

    def fail_second(*args, **kwargs):
        if args[0] != mid:
            raise RuntimeError("evidence unavailable")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "add_evidence", fail_second)
    assert ingest(store, "Rust", claim("Rust", mid), claim("Golang")) == (0, 0)
    assert store.list_memories() == before
    assert len(store.list_versions(mid)) == 1 and not store.list_evidence(mid)
    assert store.search("Python", source="memory") and not store.search("Rust", source="memory")
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_extract_current_real_dialogue_only(store):
    model = Mock()
    model.chat.return_value.content = json.dumps([claim("真实陈述")])
    ms = MemorySubsystem(store, MemoryExtractor(model, store, str(store.db_path) + ".log"))
    history = [{"role": "user", "content": "旧轮次"},
               {"role": "user", "content": "真实陈述"},
               {"role": "assistant", "content": "扣住", "_meta": {"synthetic": "held_answer"}},
               {"role": "user", "content": "内部提醒", "_meta": {"synthetic": "budget"}},
               {"role": "user", "content": "旧计划", "_meta": {"synthetic": "turn_context"}},
               {"role": "assistant", "content": "收到"}]
    assert ms.ingest(history, "s") == (1, 0)
    expected = "用户: 真实陈述\n模型: 收到"
    assert model.chat.call_args.kwargs["messages"][-1]["content"] == expected
    with store._connect() as conn:
        assert conn.execute("SELECT content FROM events").fetchall() == [(expected,)]
    assert ms.ingest(history[2:], "s") == (0, 0)
    assert model.chat.call_count == 1


def test_clarification_and_one_off_task_are_not_preferences(store):
    assert ingest(store, "对比的是 main 还是开发分支？",
                  dict(claim("用户经常核对分支"), semantic_type="preference")) == (0, 0)
    assert ingest(store, "帮我写一份对比文档",
                  dict(claim("用户要对比文档"), semantic_type="intent")) == (0, 0)
    assert ingest(store, "我一直喜欢 Python",
                  dict(claim("我一直喜欢 Python"), semantic_type="preference")) == (1, 0)


def test_tool_evidence_requires_verbatim_quote(store):
    model = Mock()
    model.chat.return_value.content = json.dumps([
        dict(claim("当前提交 abc12345"), tool_quote="abc12345"),
        dict(claim("另一个提交 def67890"), tool_quote="def67890")])
    ms = MemorySubsystem(store, MemoryExtractor(model, store, str(store.db_path) + ".log"))
    history = [{"role": "user", "content": "https://example.org/main 对比版本"},
               {"role": "tool", "tool_call_id": "t1", "content": "abc12345\n原始输出"},
               {"role": "assistant", "content": "提交 abc12345"}]
    assert ms.ingest(history, "s") == (2, 0)
    assert "原始输出" not in model.chat.call_args.kwargs["messages"][-1]["content"]
    wrong, right = store.list_memories()
    assert right["state"] == "inferred"
    ev, = store.list_evidence(right["id"])
    assert ev["kind"] == "indirect" and ev["snippet"] == "abc12345"
    with store._connect() as conn:
        assert conn.execute("SELECT source FROM events WHERE id=?", (ev["event_id"],)).fetchone() == ("t1",)
    assert store.list_evidence(wrong["id"])[0]["snippet"] == ""


def test_history_rejects_generic_and_synthetic_matches(store):
    sid = store.create_session()
    store.save_history(sid, [
        {"role": "user", "content": "对比版本 教案课时"},
        {"role": "user", "content": "对比版本 main 内部计划", "_meta": {"synthetic": "turn_context"}},
        {"role": "user", "content": "对比版本 main 分支实际差异"}])
    expander = Mock()
    expander.expand_query.return_value = ["对比版本"]
    lines = MemorySubsystem(store, expander).retrieve(MemoryQuery("对比版本 main 分支"))["hist_lines"]
    assert len(lines) == 1 and "实际差异" in lines[0]


def test_same_topic_different_semantics_preserves_existing_fact(store):
    mid = store.add_memory("s", "项目使用 Python", semantic_type="fact")
    assert ingest(store, "我喜欢 Python", dict(
        claim("我喜欢 Python", mid), semantic_type="preference")) == (1, 0)
    assert len(store.list_memories()) == 2
    assert store.list_versions(mid)[0]["fact"] == "项目使用 Python"
    assert ingest(store, "我以后要长期学习 Python", dict(
        claim("我以后要长期学习 Python"), semantic_type="intent", scope="durable")) == (1, 0)


def test_link_text_does_not_support_branch_or_synthetic_claim(store):
    model = Mock()
    model.chat.return_value.content = json.dumps([claim("main 实际提交为 abc123"), claim("已用 51 轮")])
    ms = MemorySubsystem(store, MemoryExtractor(model, store, str(store.db_path) + ".log"))
    history = [{"role": "user", "content": "https://example.org/compare/main...fork 帮我看看"},
               {"role": "user", "content": "已用 51 轮", "_meta": {"synthetic": "budget"}}]
    assert ms.ingest(history, "s") == (1, 0)
    assert store.list_memories()[0]["fact"] == "main 实际提交为 abc123"
    for mem in store.list_memories():
        assert mem["state"] == "inferred"
        assert store.list_evidence(mem["id"])[0]["snippet"] == ""


def test_history_comparison_needs_more_than_version_or_compare(store):
    sid = store.create_session()
    store.save_history(sid, [
        {"role": "user", "content": "对比一下教案内容和旧版本"},
        {"role": "user", "content": "对比一下数据库索引的版本"}])
    expander = Mock()
    expander.expand_query.return_value = ["对比"]
    ms = MemorySubsystem(store, expander)
    assert not ms.retrieve(MemoryQuery("全面对比一下这一版本和项目最新版本的区别"))["hist_lines"]
    lines = ms.retrieve(MemoryQuery("对比一下数据库版本"))["hist_lines"]
    assert len(lines) == 1 and "数据库" in lines[0]
