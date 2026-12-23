import pytest
from test_context_request import make


@pytest.mark.parametrize("path", ["recall", "history"])
@pytest.mark.parametrize("change", ["none", "pause_cycle", "stop", "owner", "session", "before"])
def test_query_expansion_binding(tmp_path, monkeypatch, path, change):
    a, _ = make(tmp_path, monkeypatch)
    a._ensure_session()
    a._turn_id = "test-turn"
    a._context_refs = {}
    a._input_source.busy.begin(a.current_session_id)
    sid, owner = a.current_session_id, a._session_owner
    source = a.session_store.create_session()
    a.session_store.save_history(source, [dict(role="user", content="alpha observation")])
    searches, expansions = [], []
    search = a.session_store.search
    def record(*args, **kw):
        if kw.get("source") == "message":
            searches.append(args)
        return search(*args, **kw)
    monkeypatch.setattr(a.session_store, "search", record)
    def expand(query):
        expansions.append(query)
        if change == "pause_cycle":
            a.session_store.set_control(sid, owner, "pause")
            a.session_store.set_control(sid, owner, "continue")
        elif change == "stop":
            a._input_source.busy.submit("/p")
        elif change == "owner":
            a.session_store.release_session_lock(sid, owner)
        elif change == "session":
            a.current_session_id = a.session_store.create_session()
        return ["alpha"]
    monkeypatch.setattr(a.memory_extractor, "expand_query", expand)
    if change == "before":
        a.session_store.set_control(sid, owner, "pause")
    result = a.recall_memories("alpha") if path == "recall" else a._retrieve_history_evidence("alpha")
    lines = result["hist_lines"] if path == "recall" else result
    if change == "none":
        assert searches and lines
    else:
        assert not searches and not lines
        if path == "recall":
            assert result["coverage"]["history"]["binding_invalidated"]
    assert len(expansions) == (0 if change == "before" else 1)
