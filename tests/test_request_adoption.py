import hashlib
import os

import pytest
from test_context_request import make


def test_request_is_adopted_once(tmp_path, monkeypatch):
    a, _ = make(tmp_path, monkeypatch)
    a.chat("hello")
    snap = a.session_store.runtime_snapshot(a.current_session_id)
    snap["request_id"] = "one-request"
    assert a._accept_request(snap)
    assert not a._accept_request(dict(snap))


def write_source(target):
    if target.suffix == ".docx":
        import docx
        doc = docx.Document()
        doc.add_paragraph("old-source-value")
        doc.save(target)
    elif target.suffix == ".pdf":
        import pymupdf
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72, 72), "old-source-value")
            doc.save(str(target))
    else:
        target.write_text("old-source-value")


@pytest.mark.parametrize("ext", ["txt", "docx", "pdf"])
@pytest.mark.parametrize("when", ["before", "return", "unchanged"])
def test_file_observation_revalidated(tmp_path, monkeypatch, when, ext):
    target = tmp_path / f"source.{ext}"
    write_source(target)
    a, sent = make(tmp_path, monkeypatch, [("read_file", {"path": str(target)})])
    chat = a.llm.chat
    build = a._build_request
    def request(snapshot):
        if when == "before" and any(m.get("role") == "tool" for m in a.history):
            target.write_text("changed")
            a._review_prompt = "derived-review-marker"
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
    if when == "before":
        assert "old-source-value" not in str(sent[1:])
        assert "derived-review-marker" not in str(sent[1:])
        assert "本轮运行情况" not in str(sent[1:])
        assert "重新读取" in str(sent[-1])
    else:
        assert "old-source-value" in str(sent[-1])
        if when == "unchanged":
            assert "本轮运行情况" in str(sent[-1])
        assert ("answer-must-be-rejected" in result) == (when == "unchanged")


@pytest.mark.parametrize("ext", ["docx", "pdf"])
def test_document_task_observation(tmp_path, monkeypatch, ext):
    target = tmp_path / f"source.{ext}"
    write_source(target)
    version = hashlib.sha256(target.read_bytes()).hexdigest()
    a, _ = make(tmp_path, monkeypatch, [("read_file", {"path": str(target)})])
    a.task_command("/task set Read the specified file")
    store, sid = a.session_store, a.current_session_id
    task_id = store.runtime_snapshot(sid)["task"]["id"]
    a.chat("Read the specified file")
    msg, = [m for m in store.load_history(sid) if m["role"] == "tool"]
    assert "old-source-value" in msg["content"]
    obs = msg["_meta"]["observation"]
    assert obs["task_id"] == task_id
    assert obs["target"] == str(target)
    assert obs["version"] == obs["file_version"] == version
    assert store.task_files(sid, task_id) == [(os.path.normcase(target), version, None)]


@pytest.mark.parametrize("ext", ["docx", "pdf"])
def test_document_snapshot(tmp_path, monkeypatch, ext):
    from tools.read_file import read_file_handler
    from tools.registry import ReadReceipt

    target = tmp_path / f"source.{ext}"
    write_source(target)
    original = target.read_bytes()
    if ext == "docx":
        import docx as parser
        name = "Document"
    else:
        import pymupdf as parser
        name = "open"
    parse = getattr(parser, name)

    def replace_at_parse(*args, **kwargs):
        target.write_bytes(b"changed")
        return parse(*args, **kwargs)

    monkeypatch.setattr(parser, name, replace_at_parse)
    result = read_file_handler(str(target), offset=99, limit=1)
    assert target.read_bytes() == b"changed"
    assert isinstance(result, ReadReceipt)
    assert result.startswith(f"# {target.name}")
    assert "old-source-value" in result
    assert result.target == str(target)
    assert result.version == hashlib.sha256(original).hexdigest()


@pytest.mark.parametrize("ext", ["docx", "pdf"])
def test_document_cancel_and_parse_error(tmp_path, monkeypatch, ext):
    from tools import read_file
    from tools.registry import ReadReceipt

    target = tmp_path / f"broken.{ext}"
    target.write_bytes(b"broken")
    with monkeypatch.context() as patch:
        patch.setattr(read_file, "open", lambda *a: pytest.fail("read before consent"), raising=False)
        result = read_file.read_file_handler(str(target), _confirm=lambda _: "n")
        assert result == "[用户取消] 文件未读取"
        assert not isinstance(result, ReadReceipt)
    result = read_file.read_file_handler(str(target), _confirm=lambda _: "")
    assert result.startswith(f"[错误] 解析 .{ext} 失败")
    assert not isinstance(result, ReadReceipt)
