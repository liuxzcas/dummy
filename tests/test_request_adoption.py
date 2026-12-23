import pytest
from test_context_request import make


def test_request_is_adopted_once(tmp_path, monkeypatch):
    a, _ = make(tmp_path, monkeypatch)
    a.chat("hello")
    snap = a.session_store.runtime_snapshot(a.current_session_id)
    snap["request_id"] = "one-request"
    assert a._accept_request(snap)
    assert not a._accept_request(dict(snap))


@pytest.mark.parametrize("when", ["before", "return"])
def test_file_observation_revalidated(tmp_path, monkeypatch, when):
    target = tmp_path / "source.txt"
    target.write_text("old-source-value")
    a, sent = make(tmp_path, monkeypatch, [("read_file", {"path": str(target)})])
    chat = a.llm.chat
    build = a._build_request
    def request(snapshot):
        if when == "before" and any(m.get("role") == "tool" for m in a.history):
            target.write_text("changed")
        return build(snapshot)
    monkeypatch.setattr(a, "_build_request", request)
    def respond(**kwargs):
        result = chat(**kwargs)
        if when == "return" and any(m.get("role") == "tool" for m in kwargs["messages"]):
            target.write_text("changed")
        return result
    monkeypatch.setattr(a.llm, "chat", respond)
    a.llm.final_text = "answer-must-be-rejected"
    result = a.chat("Read the specified file")
    if when == "return":
        assert "answer-must-be-rejected" not in result
    else:
        assert "old-source-value" not in str(sent[-1])
        assert "重新读取" in str(sent[-1])
