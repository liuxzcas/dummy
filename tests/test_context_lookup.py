"""P4 tests: use the production chat loop and real SQLite, never an API."""
import json
import pytest
import core
import memory_select
from conftest import ScriptedLLM, pairing_ok
from session_store import SessionStore
from tools import create_default_registry

pytestmark = pytest.mark.core


def make(tmp_path, monkeypatch, args):
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    llm = ScriptedLLM([("lookup_context", a) for a in args], bypass_text="[]")
    agent = core.DummyAgent(llm, create_default_registry(),
                            session_store=SessionStore(str(tmp_path / "lookup.db")))
    agent.autopilot = True
    agent.memory_extractor.log_path = str(tmp_path / "mem.jsonl")
    sent = []
    chat = llm.chat

    def capture(**kw):
        if kw.get("tools"):
            sent.append(kw)
        return chat(**kw)
    llm.chat = capture
    return agent, sent


def replies(request):
    return [m["content"] for m in request["messages"] if m["role"] == "tool"]


@pytest.mark.parametrize("values", [(3, 9), (9, 3)])
def test_expand_real_counterevidence_in_request_only(tmp_path, monkeypatch, values):
    a, sent = make(tmp_path, monkeypatch, [{"source": "memory"}] * 2)
    for value in values:
        a.session_store.add_memory("s", f"用户的时区是 UTC+{value}", source="user_said")
    a.chat("我的时区")
    assert "UTC+" not in str(sent[0])
    assert any(t["function"]["name"] == "lookup_context" for t in sent[0]["tools"])
    first = replies(sent[1])[0]
    assert "UTC+3" in first and "UTC+9" in first
    assert "review_group" in first
    assert "no_progress" in replies(sent[2])[-1]
    assert "UTC+" not in str(a.history)
    assert "UTC+" not in str(a.session_store.load_history(a.current_session_id))
    assert all(pairing_ok(x["messages"])[0] for x in sent)
    a.chat("hello")
    assert "UTC+" not in str(sent[-1])


def test_lookup_widens_window(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "MEMORY_RECALL_LIMIT", 1)
    a, sent = make(tmp_path, monkeypatch, [{"source": "memory"}])
    for value in (3, 9):
        a.session_store.add_memory("s", f"用户的时区是 UTC+{value}", source="user_said")
    a.chat("我的时区")
    assert "检索窗口" in str(sent[0])
    assert replies(sent[1])[0].count("UTC+") == 2


def test_three_attempt_cap_and_expired_next_turn(tmp_path, monkeypatch):
    args = [{"source": "memory", "query": "unknown"}] * 7
    a, sent = make(tmp_path, monkeypatch, args)
    a.chat("hello")
    assert len(sent) == 4
    assert replies(sent[-1]) == ["no_match", "no_progress", "no_progress"]
    assert not any(t["function"]["name"] == "lookup_context" for t in sent[-1]["tools"])
    assert replies({"messages": a.history})[-1] == "limit_reached"
    assert a.tools.dispatch("lookup_context", {"source": "memory"}) == "invalid_query"


def test_archive_invalidates_expansion_before_send(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source": "memory", "query": "alpha"}])
    mid = a.session_store.add_memory("s", "alpha private", source="user_said")
    original = a._build_request
    def check(snapshot):
        if sent:
            a.session_store.govern_archive(mid)
        return original(snapshot)
    a._build_request = check
    a.chat("hello")
    assert replies(sent[-1]) == ["stale"]
    assert "alpha private" not in str(sent)


def test_inactive_and_duplicate_search(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory", "query": q}
                                          for q in ("alpha", "ALPHA", "private")])
    a.session_store.add_memory("s", "alpha private", source="user_said")
    a.session_store.add_memory("s", "alpha hidden", source="user_said", lifecycle="archived")
    a.chat("hello")
    assert "alpha private" in replies(sent[-1])[0]
    assert "alpha hidden" not in str(sent)
    assert replies(sent[-1])[1:] == ["no_progress", "no_progress"]


def test_over_budget_returns_no_partial_values(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory", "query":"alpha"}])
    for i in range(4):
        a.session_store.add_memory("s", "alpha" + " x" * 350 + str(i), source="user_said")
    a.chat("hello")
    assert replies(sent[-1]) == ["budget_incomplete"]


def test_same_turn_explicit_history_and_activity(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"history", "query":"alpha"},
                                           {"source":"activity"}])
    sid = a.session_store.create_session()
    a.session_store.save_history(sid, [
        {"role":"user","content":"alpha visible"},
        {"role":"user","content":"alpha secret","_meta":{"synthetic":"budget"}}])
    a.chat("hello")
    first, second = replies(sent[-1])
    assert "visible" in first and "secret" not in first
    assert json.loads(second)["status"] == "observations"
    assert "visible" not in str(a.history)


def test_stop_during_lookup_withholds_response(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory", "query":"alpha"}])
    a.session_store.add_memory("s", "alpha private", source="user_said")
    original = a.memory_subsystem.expand_current
    def stop(*args, **kw):
        result = original(*args, **kw)
        a._input_source.busy.submit("/p")
        return result
    a.memory_subsystem.expand_current = stop
    assert a.chat("hello") == core.INTERRUPTED_TEXT
    assert len(sent) == 1
    assert pairing_ok(a.history)[0] and "private" not in str(a.history)


def test_no_lookup_during_unresolved_attempt(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory"}])
    a._ensure_session()
    a.session_store.prepare_attempt(a.current_session_id, a._session_owner, "terminal", "x")
    a.chat("hello")
    assert not sent
    assert a.llm.main_calls == 0


def test_query_constraints_and_limit_on_invalid_requests(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [
        {"source":"memory", "query":" "}, {"source":"memory", "query":"*"},
        {"source":"memory", "query":"alpha", "session_id":"other"},
        {"source":"activity"}])
    a.chat("hello")
    assert replies(sent[3]) == ["invalid_query"] * 3
    assert replies({"messages": a.history})[-1] == "limit_reached"


def test_no_second_copy_of_auto_supplied_value(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory"}])
    a.session_store.add_memory("s", "alpha single", source="user_said")
    a.chat("alpha")
    assert replies(sent[1]) == ["no_progress"]
    assert str(sent[1]["messages"]).count("alpha single") == 1


def test_history_deletion_before_delivery(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"history", "query":"alpha"}])
    sid = a.session_store.create_session()
    a.session_store.save_history(sid, [{"role":"user", "content":"alpha restricted"}])
    original = a._build_request
    def check(snapshot):
        if sent:
            a.session_store.delete_session(sid)
        return original(snapshot)
    a._build_request = check
    a.chat("hello")
    assert replies(sent[1]) == ["stale"]
    assert "restricted" not in str(sent[1]["messages"][-1])


def test_revision_clears_lookup_material_and_preserves_quota(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory", "query":"alpha"}])
    a.session_store.add_memory("s", "alpha private", source="user_said")
    original = a._build_request
    def check(snapshot):
        if sent:
            a._append_revision("now use another dataset")
            assert a._lookup.remaining == 2
        return original(snapshot)
    a._build_request = check
    a.chat("hello")
    assert replies(sent[-1]) == ["stale"]
    assert "alpha private" not in str(sent)


def test_second_window_still_truncated(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory", "query":"alpha"}])
    for i in range(33):
        a.session_store.add_memory("s", f"alpha {i}", source="user_said")
    a.chat("hello")
    assert replies(sent[1]) == ["window_incomplete"]


def test_lookup_source_failure_is_not_a_no_match(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory", "query":"alpha"}])
    def fail(*args, **kw):
        raise RuntimeError("internal detail")
    monkeypatch.setattr(a.memory_subsystem, "expand_current", fail)
    a.chat("hello")
    assert replies(sent[1]) == ["source_error"]
    assert "internal detail" not in str(sent)


def test_stop_during_materialization_prevents_late_request(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory", "query":"alpha"}])
    a.session_store.add_memory("s", "alpha private", source="user_said")
    original = a.memory_subsystem.expand_current
    count = []
    def stop_on_recheck(*args, **kw):
        count.append(1)
        if len(count) == 2:
            a._input_source.busy.submit("/p")
        return original(*args, **kw)
    a.memory_subsystem.expand_current = stop_on_recheck
    assert a.chat("hello") == core.INTERRUPTED_TEXT
    assert len(count) == 2 and len(sent) == 1
    assert "alpha private" not in str(a.history)


def test_budget_is_shared_between_queries(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [
        {"source":"memory", "query":term} for term in ("alpha", "beta")])
    for term in ("alpha", "beta"):
        a.session_store.add_memory("s", term + " x" * 700, source="user_said")
    a.chat("hello")
    one, two = replies(sent[-1])
    assert "alpha" in one and two == "budget_incomplete"
    assert len(one) < 2400


def test_expansion_does_not_override_quality_gate(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [{"source":"memory", "query":"alpha"}])
    a.session_store.add_memory("s", "alpha strong", source="user_said")
    mid = a.session_store.add_memory("s", "alpha weak", confidence=.1, source="unknown")
    with a.session_store._connect() as conn, conn:
        conn.execute("UPDATE memories SET updated_at='2020-01-01T00:00:00+00:00' WHERE id=?", (mid,))
    a.chat("hello")
    assert replies(sent[-1]) == ["partial_group"]

CURRENT = {"source": "current"}


@pytest.mark.parametrize("values", [(3, 9), (9, 3)])
def test_short_search_miss_then_expand_original_hits(tmp_path, monkeypatch, values):
    a, sent = make(tmp_path, monkeypatch, [
        {"source": "memory", "query": "时区"}, CURRENT, CURRENT])
    for value in values:
        a.session_store.add_memory("s", f"用户的时区是 UTC+{value}", source="user_said")
    a.chat("我的时区是什么？")
    assert "UTC+" not in str(sent[0])
    assert replies(sent[1]) == ["no_match"]
    body = json.loads(replies(sent[2])[1])
    assert body["source"] == "current" and body["status"] == "review_group"
    assert {r["fact"] for r in body["records"]} == {f"用户的时区是 UTC+{v}" for v in values}
    assert all("id" not in r and "version_id" not in r for r in body["records"])
    assert replies(sent[3])[-1] == "no_progress"
    assert "UTC+" not in str(a.session_store.load_history(a.current_session_id))


@pytest.mark.parametrize("facts", [
    ("alpha quota 12", "alpha quota 15"),
    ("alpha allowed", "alpha not allowed"),
    ("alpha supports French", "alpha supports German"),
    ("alpha Paris branch", "alpha Lyon branch"),
])
@pytest.mark.parametrize("reverse", [True, False])
def test_expand_budget_gap_without_inferring_conflict(tmp_path, monkeypatch, facts, reverse):
    monkeypatch.setattr(core, "MEMORY_BLOCK_BUDGET", 1)
    a, sent = make(tmp_path, monkeypatch, [CURRENT])
    for value in reversed(facts) if reverse else facts:
        a.session_store.add_memory("s", value, source="user_said")
    a.chat("alpha")
    body = json.loads(replies(sent[1])[0])
    assert body["status"] == "review_group"
    assert {r["fact"] for r in body["records"]} == set(facts)


def offered(request):
    fn = next(t["function"] for t in request["tools"] if t["function"]["name"] == "lookup_context")
    return "current" in fn["parameters"]["properties"]["source"]["enum"]


@pytest.mark.parametrize("change", ["archive", "replace", "add", "revision"])
def test_current_gap_expires_as_a_unit(tmp_path, monkeypatch, change):
    a, sent = make(tmp_path, monkeypatch, [CURRENT])
    store = a.session_store
    mid = store.add_memory("s", "用户的时区是 UTC+3", source="user_said")
    store.add_memory("s", "用户的时区是 UTC+9", source="user_said")
    original = a._build_request

    def check(snapshot):
        if sent:
            if change == "revision":
                a._append_revision("改查客户的语言")
                assert a._lookup.remaining == 2 and a._lookup.chars < 2400
            elif change == "archive":
                store.govern_archive(mid)
            elif change == "replace":
                store.add_memory("s", "用户的时区是 UTC+8", source="user_said", replace_id=mid)
            else:
                store.add_memory("s", "用户的时区是 UTC+4", source="user_said")
        return original(snapshot)
    a._build_request = check
    a.chat("我的时区是什么？")
    assert offered(sent[0]) and not offered(sent[1])
    assert replies(sent[1]) == ["stale"]
    assert "UTC+" not in str(sent)


def test_current_is_not_a_search_or_cross_turn_handle(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [dict(CURRENT, query="other"), CURRENT,
                                          {"source": "memory"}])
    for i in (3, 9):
        a.session_store.add_memory("s", f"用户的时区是 UTC+{i}", source="user_said")
    a.chat("我的时区是什么？")
    assert offered(sent[0])
    first, second, third = replies(sent[-1])
    assert first == "invalid_query" and third == "no_progress"
    assert second.count("UTC+") == 2
    a.chat("unmatched")
    assert not offered(sent[-1]) and "UTC+" not in str(sent[-1])


def test_no_current_for_zero_hits_or_unaffordable_group(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [CURRENT])
    for i in range(4):
        a.session_store.add_memory("s", "alpha" + " x" * 350 + str(i), source="user_said")
    a.chat("alpha")
    assert not offered(sent[0]) and replies(sent[1]) == ["stale"]
    a.chat("unmatched")
    assert not offered(sent[-1])


@pytest.mark.parametrize("stage", ["dispatch", "delivery"])
def test_stop_while_expanding_current(tmp_path, monkeypatch, stage):
    a, sent = make(tmp_path, monkeypatch, [CURRENT])
    for value in (3, 9):
        a.session_store.add_memory("s", f"用户的时区是 UTC+{value}", source="user_said")
    expand = a.memory_subsystem.expand_current
    calls = []

    def stop(*args, **kwargs):
        calls.append(1)
        if len(calls) == (1 if stage == "dispatch" else 2):
            a._input_source.busy.submit("/p")
        return expand(*args, **kwargs)

    monkeypatch.setattr(a.memory_subsystem, "expand_current", stop)
    assert a.chat("我的时区是什么？") == core.INTERRUPTED_TEXT
    assert len(sent) == 1 and offered(sent[0])
    assert "UTC+" not in str(a.history) and a._lookup is None


def test_change_between_discovery_and_dispatch_rejects_surviving_value(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [CURRENT])
    mid = a.session_store.add_memory("s", "用户的时区是 UTC+3", source="user_said")
    a.session_store.add_memory("s", "用户的时区是 UTC+9", source="user_said")
    dispatch = a.tools.dispatch

    def revoke(name, arguments):
        a.session_store.govern_archive(mid)
        return dispatch(name, arguments)

    monkeypatch.setattr(a.tools, "dispatch", revoke)
    a.chat("我的时区是什么？")
    assert offered(sent[0]) and replies(sent[1]) == ["stale"]
    assert "UTC+" not in str(sent)


@pytest.mark.parametrize("source", ["memory", "current"])
def test_recheck_allows_ranking_changes_only(tmp_path, monkeypatch, source):
    monkeypatch.setattr(core, "MEMORY_BLOCK_BUDGET", 20)
    a, sent = make(tmp_path, monkeypatch, [{"source": source}])
    for fact in ("Orchid north depot locker K82", "Orchid south depot locker L36"):
        a.session_store.add_memory("s", fact, source="user_said")
    expand = a.memory_subsystem.expand_current
    calls = []

    def reorder(*args, **kwargs):
        status, items = expand(*args, **kwargs)
        calls.append(1)
        return status, sorted(items, key=lambda x: x.id, reverse=len(calls) > 1)

    monkeypatch.setattr(a.memory_subsystem, "expand_current", reorder)
    a.chat("Orchid south depot locker code?")
    body = json.loads(replies(sent[1])[0])
    assert [r["fact"][-3:] for r in body["records"]] == ["K82", "L36"]


WIDEN = {"source": "widen"}


def offers_widen(request):
    fn = next(t["function"] for t in request["tools"] if t["function"]["name"] == "lookup_context")
    return "widen" in fn["parameters"]["properties"]["source"]["enum"]


@pytest.mark.parametrize("values", [(3, 9), (9, 3)])
def test_widen_after_failed_rewrite(tmp_path, monkeypatch, values):
    monkeypatch.setattr(core, "MEMORY_RECALL_LIMIT", 1)
    a, sent = make(tmp_path, monkeypatch, [
        {"source": "memory", "query": "时区 时间 zone"}, WIDEN, WIDEN])
    for v in values:
        a.session_store.add_memory("s", f"用户的时区是 UTC+{v}", source="user_said")
    searches = []
    search = a.session_store.search

    def trace(query, **kw):
        if kw.get("source") == "memory":
            searches.append((query, kw["limit"]))
        return search(query, **kw)

    monkeypatch.setattr(a.session_store, "search", trace)
    question = "我的时区是什么？"
    a.chat(question)
    assert replies(sent[1]) == ["no_match"]
    assert offers_widen(sent[0]) and offers_widen(sent[1]) and not offered(sent[0])
    assert "UTC+" not in str(sent[1])
    body = json.loads(replies(sent[2])[1])
    assert body["source"] == "widen" and body["status"] == "review_group"
    assert {r["fact"] for r in body["records"]} == {f"用户的时区是 UTC+{v}" for v in values}
    assert (question, 2) in searches and (question, 33) in searches
    assert not offers_widen(sent[2]) and replies(sent[3])[-1] == "no_progress"
    assert "UTC+" not in str(a.session_store.load_history(a.current_session_id))


def window_agent(tmp_path, monkeypatch, args, count=3, padding=""):
    monkeypatch.setattr(core, "MEMORY_RECALL_LIMIT", 1)
    a, sent = make(tmp_path, monkeypatch, args)
    for i in range(count):
        a.session_store.add_memory("s", f"Orchid depot locker K{i}{padding}", source="user_said")
    return a, sent


def test_widen_discovers_beyond_probe_and_rejects_query(tmp_path, monkeypatch):
    a, sent = window_agent(tmp_path, monkeypatch, [
        dict(WIDEN, query="another"), WIDEN, {"source": "memory"}])
    a.chat("Orchid depot locker")
    assert replies(sent[1]) == ["invalid_query"]
    assert offers_widen(sent[1])
    records = json.loads(replies(sent[2])[1])["records"]
    assert {r["fact"] for r in records} == {f"Orchid depot locker K{i}" for i in range(3)}
    assert replies(sent[3])[-1] == "no_progress"
    a.chat("unmatched")
    assert not offers_widen(sent[-1]) and "locker K" not in str(sent[-1])


@pytest.mark.parametrize("count,padding,status", [
    (33, "", "window_incomplete"), (4, " x" * 350, "budget_incomplete")])
def test_widen_never_returns_partial_window(tmp_path, monkeypatch, count, padding, status):
    # Isolate the window cap from the absolute relevance gate tested separately.
    monkeypatch.setattr(memory_select, "SMALL_CORPUS", 40)
    a, sent = window_agent(tmp_path, monkeypatch, [WIDEN, WIDEN], count, padding)
    a.chat("Orchid depot locker")
    assert offers_widen(sent[0]) and not offers_widen(sent[1])
    assert replies(sent[2]) == [status, "no_progress"]
    assert "locker K" not in str(sent)


@pytest.mark.parametrize("change", ["archive", "replace", "revision", "stop", "late_add"])
def test_widen_invalidated(tmp_path, monkeypatch, change):
    a, sent = window_agent(tmp_path, monkeypatch, [WIDEN])
    dispatch = a.tools.dispatch
    build = a._build_request

    def before(name, args):
        mid = a._lookup.gap.overflow_ref[0]
        if change == "archive":
            a.session_store.govern_archive(mid)
        elif change == "replace":
            a.session_store.add_memory("s", "Orchid depot locker K8", replace_id=mid, source="user_said")
        result = dispatch(name, args)
        if change == "stop":
            a._input_source.busy.submit("/p")
        return result

    def after(snapshot):
        if sent and change == "revision":
            a._append_revision("Switch to a different depot")
            assert a._lookup.remaining == 2 and a._lookup.chars < 2400
        if sent and change == "late_add":
            a.session_store.add_memory("s", "Orchid depot locker K9", source="user_said")
        return build(snapshot)

    monkeypatch.setattr(a.tools, "dispatch", before)
    monkeypatch.setattr(a, "_build_request", after)
    answer = a.chat("Orchid depot locker")
    if change == "stop":
        assert answer == core.INTERRUPTED_TEXT and len(sent) == 1
    else:
        assert replies(sent[1]) == ["stale"] and not offers_widen(sent[1])
    assert "locker K" not in str(sent) and "locker K" not in str(a.history)


def test_widen_not_offered_at_maximum_window(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_select, "SMALL_CORPUS", 40)
    a, sent = window_agent(tmp_path, monkeypatch, [WIDEN], count=33)
    monkeypatch.setattr(core, "MEMORY_RECALL_LIMIT", 32)
    a.chat("Orchid depot locker")
    assert not offers_widen(sent[0]) and replies(sent[1]) == ["stale"]


def test_widen_does_not_override_weak_initial_match(tmp_path, monkeypatch):
    a, sent = window_agent(tmp_path, monkeypatch, [WIDEN], count=33)
    a.chat("Orchid depot locker")
    assert not offers_widen(sent[0]) and replies(sent[1]) == ["stale"]


def test_widen_refuses_low_quality_tail(tmp_path, monkeypatch):
    a, sent = window_agent(tmp_path, monkeypatch, [WIDEN], count=2)
    mid = a.session_store.add_memory("s", "Orchid weak " + "extra " * 50,
                                     confidence=.1, source="unknown")
    with a.session_store._connect() as conn, conn:
        conn.execute("UPDATE memories SET updated_at='2020-01-01T00:00:00+00:00' WHERE id=?", (mid,))
    a.chat("Orchid depot locker")
    assert offers_widen(sent[0]) and replies(sent[1]) == ["partial_group"]
    assert "locker K" not in str(sent)


def test_widen_default_window_in_one_call(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [WIDEN])
    facts = {f"Violet ferry port P{i:02}" for i in range(11)}
    for fact in sorted(facts):
        a.session_store.add_memory("s", fact, source="user_said")
    a.chat("Violet ferry port list")
    assert offers_widen(sent[0]) and "port P" not in str(sent[0])
    body = replies(sent[1])[0]
    assert len(body) <= 2400
    assert {r["fact"] for r in json.loads(body)["records"]} == facts


@pytest.mark.parametrize("constraint", ["仅适用于客户", "仅限北仓，周末不适用", "Only for depot B"])
def test_initial_request_keeps_scope_with_fact(tmp_path, monkeypatch, constraint):
    a, sent = make(tmp_path, monkeypatch, [{"source": "memory"}])
    a.session_store.add_memory("s", "会议室编号为 Q65", source="user_said",
                               state="confirmed", constraints=constraint)
    a.chat("我的会议室编号？")
    for request in sent:
        messages = request["messages"]
        data = next(m["content"] for m in messages if m["role"] == "user" and "Q65" in m["content"])
        assert constraint in data
        assert constraint not in messages[0]["content"]
    assert replies(sent[1]) == ["no_progress"]
    assert constraint not in str(a.session_store.load_history(a.current_session_id))


def test_scope_and_fact_share_budget_and_expand_together(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "MEMORY_BLOCK_BUDGET", 40)
    a, sent = make(tmp_path, monkeypatch, [CURRENT])
    constraint = "仅适用于客户在北仓办公室预订的工作日会议，不适用于用户本人"
    a.session_store.add_memory("s", "会议室编号为 Q65", source="user_said",
                               state="confirmed", constraints=constraint)
    a.chat("我的会议室编号？")
    assert "Q65" not in str(sent[0]) and offered(sent[0])
    record, = json.loads(replies(sent[1])[0])["records"]
    assert record["fact"] == "会议室编号为 Q65" and record["constraints"] == constraint


def test_equal_fact_different_scopes_remain_distinct(tmp_path, monkeypatch):
    a, sent = make(tmp_path, monkeypatch, [CURRENT])
    scopes = {"仅适用于客户", "仅适用于用户本人"}
    for scope in sorted(scopes):
        a.session_store.add_memory("s", "会议室编号为 Q65", source="user_said",
                                   state="confirmed", constraints=scope)
    a.chat("我的会议室编号？")
    assert offered(sent[0]) and "Q65" not in str(sent[0])
    records = json.loads(replies(sent[1])[0])["records"]
    assert {r["constraints"] for r in records} == scopes

@pytest.mark.parametrize("failure", ["archive", "unavailable"])
def test_lookup_revoked_while_answer_in_flight(tmp_path, monkeypatch, failure):
    a, sent = make(tmp_path, monkeypatch, [{"source": "memory", "query": "alpha"}])
    mid = a.session_store.add_memory("s", "alpha private", source="user_said")
    a.llm.final_text = "invalidated-lookup-answer"
    original = a.llm.chat
    def respond(**kwargs):
        result = original(**kwargs)
        if kwargs.get("tools") and any("alpha private" in str(m) for m in kwargs["messages"] if m["role"] == "tool"):
            if failure == "archive":
                a.session_store.govern_archive(mid)
            else:
                def fail(*args, **kw):
                    raise RuntimeError("source unavailable")
                monkeypatch.setattr(a._lookup, "_read", fail)
        return result
    monkeypatch.setattr(a.llm, "chat", respond)
    result = a.chat("hello")
    assert len(sent) == 2
    assert "invalidated-lookup-answer" not in str(result)
    assert "invalidated-lookup-answer" not in str(a.session_store.load_history(a.current_session_id))
