"""P3: exercise actual outgoing requests, persisted snapshots and resume."""

import pytest

import core
from conftest import ScriptedLLM, pairing_ok
from session_store import SessionStore
from tools import create_default_registry


def make(tmp_path, monkeypatch, script=()):
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    llm = ScriptedLLM(script, bypass_text="[]")
    a = core.DummyAgent(llm, create_default_registry(),
                        session_store=SessionStore(str(tmp_path / "state.db")),
                        system_prompt="Base rules")
    a.autopilot = True
    a.memory_extractor.log_path = str(tmp_path / "memory.jsonl")
    requests = []
    original = llm.chat

    def capture(**kwargs):
        if kwargs.get("tools"):
            requests.append(kwargs["messages"])
        return original(**kwargs)

    llm.chat = capture
    return a, requests


@pytest.mark.parametrize("order", [(3, 9), (9, 3)])
def test_single_sided_value_is_not_offered(tmp_path, monkeypatch, order):
    a, sent = make(tmp_path, monkeypatch)
    for z in order:
        a.session_store.add_memory("s", f"用户的时区是 UTC+{z}", source="user_said")
    a.chat("我的时区")
    assert "其他表述" in str(sent[0])
    assert "UTC+" not in str(sent[0])
    assert all(not x["hits"] for x in a.session_store.list_memories())


def test_visible_once_without_persistent_injection(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch)
    secret = "alpha-observation-793"
    a.session_store.add_memory("s", secret, source="user_said")
    a.chat("alpha")
    assert secret in str(sent[0])
    assert secret not in sent[0][0]["content"]
    sid = a.current_session_id
    assert secret not in str(a.history)
    assert secret not in str(a.session_store.load_history(sid))
    for log in tmp_path.rglob("conversation*.json"):
        assert secret not in log.read_text(encoding="utf8")
    a.session_store.release_session_lock(sid, a._session_owner)
    b, other = make(tmp_path, monkeypatch)
    assert b.resume_session(sid)
    b.chat("hello")
    assert secret not in str(other)


def test_stop_review_only_in_request(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [("read_file", {"path": "missing.txt"})])
    a.chat("检查文件")
    assert any("本轮运行情况" in str(ms) for ms in sent)
    assert all(pairing_ok(ms)[0] for ms in sent)
    assert "本轮运行情况" not in str(a.session_store.load_history(a.current_session_id))
    assert "本轮运行情况" not in str(a.history)


@pytest.mark.parametrize("source", ["memory", "history", "lesson"])
def test_revoked_before_second_request(tmp_path, monkeypatch, source):
    a, sent = make(tmp_path, monkeypatch, [("terminal", {"command": "echo test"})])
    store = a.session_store
    sid = store.create_session()
    value = "alpha-private"
    if source == "memory":
        mid = store.add_memory(sid, value, source="user_said")
        revoke = lambda: store.govern_archive(mid)
    elif source == "lesson":
        lid = store.add_lesson(sid, value)
        revoke = lambda: store.retire_lesson(lid)
    else:
        store.save_history(sid, [{"role": "user", "content": value}])
        revoke = lambda: store.delete_session(sid)

    def dispatch(*args):
        assert revoke()
        return "ok"

    a.tools.dispatch = dispatch
    a.chat("alpha")
    assert "-private" in str(sent[0])
    assert all("-private" not in str(ms) for ms in sent[1:])
    assert "无法复核" in sent[1][0]["content"]
    assert "-private" not in str(store.load_history(a.current_session_id))


def test_legacy_review_wrappers_are_not_sent_on_resume(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch)
    sid = a.session_store.create_session()
    a.session_store.save_history(sid, [
        dict(role="system", content="old"), dict(role="user", content="real"),
        dict(role="assistant", content="placeholder", _meta={"synthetic":"held_answer"}),
        dict(role="user", content="expired-review", _meta={"synthetic":"turn_context"}),
        dict(role="assistant", content="real-answer")])
    assert a.resume_session(sid)
    a.chat("hello")
    assert "expired-review" not in str(sent)
    assert "real-answer" in str(sent)


def test_search_failure_is_not_a_no_match(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch)
    a.session_store.add_memory("s", "alpha-private")
    def fail(*args, **kwargs):
        raise RuntimeError("sensitive-details")
    monkeypatch.setattr(a.session_store, "search", fail)
    a.chat("alpha")
    assert "来源读取失败" in sent[0][0]["content"]
    assert "sensitive-details" not in str(sent)
    assert "来源读取失败" not in str(a.history)


def test_revision_removes_old_context(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch)
    a.session_store.add_memory("s", "alpha-private", source="user_said")
    capture = a.llm.chat
    def revise(**kwargs):
        if kwargs.get("tools") and not sent:
            a._input_source.busy.submit("change subject")
        return capture(**kwargs)
    a.llm.chat = revise
    a.chat("alpha")
    assert "alpha-private" in str(sent[0])
    assert "alpha-private" not in str(sent[1])
    assert "change subject" in str(sent[1])


@pytest.mark.parametrize("cause", ["budget", "window"])
def test_partial_results_do_not_leak_a_single_value(tmp_path, monkeypatch, cause):
    a, sent = make(tmp_path, monkeypatch)
    for n in (50, 80):
        a.session_store.add_memory("s", f"export limit {n}", source="user_said")
    if cause == "budget":
        monkeypatch.setattr(core, "MEMORY_BLOCK_BUDGET", 43)
    else:
        monkeypatch.setattr(core, "MEMORY_RECALL_LIMIT", 1)
    a.chat("export limit")
    assert ("预算" if cause == "budget" else "检索窗口") in sent[0][0]["content"]
    assert not any(f"export limit {n}" in str(sent[0]) for n in (50, 80))
    assert all(not m["hits"] for m in a.session_store.list_memories())


def test_multimodal_request_does_not_mutate_original():
    import task_context
    from compressor import strip_meta
    image = {"type": "image_url", "image_url": {"url": "image-data"}}
    original = [dict(role="system", content="rules"), dict(role="user", content=[image])]
    request = task_context.assemble(strip_meta(original), original,
                                    {"相关历史记录:": "相关历史记录: sample-data"})
    assert "sample-data" in request[1]["content"][0]["text"]
    assert request[1]["content"][1] == image
    assert original[1]["content"] == [image] and original[0]["content"] == "rules"

@pytest.mark.parametrize("source", ["memory", "history", "lesson"])
@pytest.mark.parametrize("tool_result", [False, True])
def test_revoked_during_response_is_not_adopted(tmp_path, monkeypatch, source, tool_result):
    script = [("terminal", {"command": "echo forbidden"})] if tool_result else ()
    a, sent = make(tmp_path, monkeypatch, script)
    store = a.session_store
    sid = store.create_session()
    if source == "memory":
        ref = store.add_memory(sid, "alpha-private", source="user_said")
        revoke = lambda: store.govern_archive(ref)
    elif source == "lesson":
        ref = store.add_lesson(sid, "alpha-private")
        revoke = lambda: store.retire_lesson(ref)
    else:
        store.save_history(sid, [{"role": "user", "content": "alpha-private"}])
        revoke = lambda: store.delete_session(sid)
    original = a.llm.chat
    a.llm.final_text = "revoked-answer-marker"
    def respond(**kwargs):
        result = original(**kwargs)
        if kwargs.get("tools"):
            assert "-private" in str(kwargs["messages"])
            assert revoke()
        return result
    a.llm.chat = respond
    dispatched = []
    a.tools.dispatch = lambda *args: dispatched.append(args) or "ok"
    answer = a.chat("alpha")
    assert not dispatched
    assert "revoked-answer-marker" not in str(answer)
    assert "revoked-answer-marker" not in str(store.load_history(a.current_session_id))
