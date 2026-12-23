"""记忆测试集(分支 hermes-memory-v3,Hermes 方式:全量常驻注入+写入时蒸馏)。

覆盖:CRUD / 冲突覆盖 / FTS 双路径检索 / 解析三级容错 / 抽取写入与降级 /
事件日志 / 全量注入(容量保护/防累积/显示)/ 旁路 / CLI。
全部 mock,零 API 成本。
"""

import io
import os
from contextlib import redirect_stdout

from core import DummyAgent
from memory import MemoryExtractor, parse_facts_response
import memory_select
from memory_subsystem import MemoryQuery, MemorySubsystem
from session_store import SessionStore
from tools import ToolRegistry


import pytest  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini


def make_store(tmp_path, name="memory.db") -> SessionStore:
    return SessionStore(os.path.join(tmp_path, name))


class FakeMsg:
    def __init__(self, content="", tool_calls=None, reasoning=None):
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning_content = reasoning
        self.model_extra = {}

    def to_dict(self):
        d = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            d["tool_calls"] = self.tool_calls
        return d


class SeqLLM:
    """顺序返回预设消息;可注入异常。"""

    def __init__(self, seq):
        self.seq = list(seq)
        self.last_reasoning = None
        self.last_usage = None

    def chat(self, messages, **kwargs):
        if "tools" in kwargs:
            self.main_request = messages
        self.sent_messages = messages
        item = self.seq.pop(0)
        if isinstance(item, Exception):
            raise item
        self.last_reasoning = item.reasoning_content
        return item


class EmptyRegistry(ToolRegistry):
    def list_tools(self):
        return []


def make_agent(llm_seq, store) -> DummyAgent:
    agent = DummyAgent(SeqLLM(llm_seq), EmptyRegistry(), system_prompt="sys")
    agent.session_store = store
    agent.memory_extractor.store = store  # 同步替换,防污染真实库
    agent.current_session_id = store.create_session()
    return agent


def chat_and_capture(agent, user_input):
    buf = io.StringIO()
    with redirect_stdout(buf):
        out = agent.chat(user_input)
    return out, buf.getvalue()


# ---- 表层:CRUD / 冲突 / hits ----

def test_memory_crud(tmp_path):
    store = make_store(tmp_path)
    m1 = store.add_memory("s1", "用户偏好中文", "偏好", 0.9)
    m2 = store.add_memory("s1", "测试用 pytest", "项目", 0.8)
    assert m1 == 1 and m2 == 2
    assert [m["id"] for m in store.list_memories()] == [2, 1]
    assert store.delete_memory(m2) is True
    assert store.delete_memory(999) is False
    assert len(store.list_memories()) == 1


def test_replace_id_overwrite_commits(tmp_path):
    """冲突覆盖:replace_id 更新同 id(commit 生效是历史 bug)。"""
    store = make_store(tmp_path)
    m1 = store.add_memory("s1", "旧事实", "偏好", 0.7)
    store.add_memory("s2", "新事实", "偏好", 0.95, replace_id=m1)
    mems = {m["id"]: m for m in store.list_memories()}
    assert len(mems) == 1
    assert mems[m1]["fact"] == "新事实"
    assert mems[m1]["confidence"] == 0.95
    assert mems[m1]["hits"] == 0  # 覆盖保留使用统计


def test_hits_increment(tmp_path):
    store = make_store(tmp_path)
    m1 = store.add_memory("s1", "事实A", "偏好")
    store.increment_memory_hits([m1])
    assert {m["id"]: m["hits"] for m in store.list_memories()}[m1] == 1


# ---- 检索层:FTS memory 源(仍可用于调试/工具) ----

def test_memory_searchable_match_and_like(tmp_path):
    store = make_store(tmp_path)
    store.add_memory("s1", "pytest is the test framework", "项目", 0.8)
    store.add_memory("s1", "用户偏好中文交流", "偏好", 0.9)
    assert any(h["source"] == "memory" for h in store.search("pytest", source="memory"))
    hits = store.search("偏好", source="memory")  # 2 字 → LIKE 分支
    assert len(hits) >= 1 and hits[0]["source"] == "memory"
    assert store.search("pytest", source="message") == []


# ---- 解析层:三级容错 ----

def test_parse_facts_json_fence_regex(tmp_path):
    assert parse_facts_response('[{"fact": "a", "category": "偏好", "confidence": 0.9, "replace_id": null}]')[0]["fact"] == "a"
    assert parse_facts_response('```json\n[{"fact": "b"}]\n```')[0]["fact"] == "b"
    assert parse_facts_response('前言 [{"fact": "c"}] 后记')[0]["fact"] == "c"


def test_parse_facts_invalid_dropped(tmp_path):
    assert parse_facts_response("完全不是 JSON") == []
    assert parse_facts_response('[{"x": 1}]') == []


# ---- 抽取层:写入 / 冲突 / 降级 / 事件日志 ----

def test_extractor_write_and_conflict(tmp_path):
    store = make_store(tmp_path)
    log = os.path.join(tmp_path, "m.jsonl")
    ext = MemoryExtractor(
        SeqLLM([FakeMsg('[{"fact": "用户讨厌英语", "category": "偏好", "confidence": 0.7, "replace_id": null}]')]),
        store, log)
    n, c = ext.extract_from_history([{"role": "user", "content": "我讨厌英语"}], "s9")
    assert n == 1 and c == 0
    rid = [m["id"] for m in store.list_memories() if "讨厌英语" in m["fact"]][0]
    ext2 = MemoryExtractor(
        SeqLLM([FakeMsg(f'[{{"fact": "用户强烈讨厌英语", "category": "偏好", "confidence": 0.9, "replace_id": {rid}}}]')]),
        store, log)
    n2, c2 = ext2.extract_from_history([{"role": "user", "content": "英语真烦"}], "s9")
    mems = {m["id"]: m for m in store.list_memories()}
    assert c2 == 1 and mems[rid]["fact"] == "用户强烈讨厌英语"


def test_extractor_exception_degrades(tmp_path):
    store = make_store(tmp_path)
    log = os.path.join(tmp_path, "m.jsonl")
    ext = MemoryExtractor(SeqLLM([RuntimeError("boom")]), store, log)
    n, c = ext.extract_from_history([{"role": "user", "content": "hi"}], "s9")
    assert n == 0 and c == 0
    assert len(store.list_memories()) == 0  # 不落任何脏数据


def test_extractor_event_log(tmp_path):
    store = make_store(tmp_path)
    log = os.path.join(tmp_path, "m.jsonl")
    ext = MemoryExtractor(SeqLLM([FakeMsg('[{"fact": "x", "category": "其他", "confidence": 0.5, "replace_id": null}]')]), store, log)
    ext.extract_from_history([{"role": "user", "content": "hi"}], "s9")
    ext2 = MemoryExtractor(SeqLLM([RuntimeError("boom")]), store, log)
    ext2.extract_from_history([{"role": "user", "content": "hi"}], "s9")
    with open(log, encoding="utf-8") as f:
        content = f.read()
    assert "extract_failed" in content and "extract" in content


# ---- 注入层:相关性检索 + 三道闸门(2026-12-07 重构)----
#
# 旧行为是"全量拉取 → confidence 降序 → 塞到 400 字符停"。
# 实测三个病:装什么跟问什么无关 / 一条长记忆独占预算 / confidence 不可靠。
# 现在改为:按问句 FTS 召回 → 闸门(相关性/置信度/近似重复) → 预算作上限。


def test_inject_retrieves_by_relevance(tmp_path):
    """核心:注入内容与提问相关,而不是"置信度最高的那条"。"""
    store = make_store(tmp_path)
    store.add_memory("s1", "前端框架用 Vue", "项目", 0.9)
    store.add_memory("s1", "后端用 FastAPI", "项目", 0.9)
    agent = make_agent([FakeMsg('["前端"]'), FakeMsg("好的")], store)
    out, printed = chat_and_capture(agent, "前端框架")
    assert "🧠 注入记忆" in printed
    content = "\n".join(m["content"] for m in agent.llm.main_request)
    assert "Vue" in content, "问前端就该注入前端那条"
    assert out == "好的"


def test_inject_nothing_when_no_match(tmp_path):
    """库里没有相关内容 → 一条都不注入。

    旧实现会照样注入置信度最高的那条,即使与提问毫无关系。
    """
    store = make_store(tmp_path)
    store.add_memory("s1", "前端框架用 Vue", "项目", 0.9)
    agent = make_agent([FakeMsg('["天气"]'), FakeMsg("好的")], store)
    chat_and_capture(agent, "今天天气怎么样")
    assert "已知事实(记忆):" not in "\n".join(m["content"] for m in agent.llm.main_request)


def test_inject_hits_only_selected(tmp_path):
    """hits 只递增实际注入的条目,不是全部。"""
    store = make_store(tmp_path)
    store.add_memory("s1", "前端框架用 Vue", "项目", 0.9)
    store.add_memory("s1", "后端用 FastAPI", "项目", 0.9)
    agent = make_agent([FakeMsg('["前端"]'), FakeMsg("好的")], store)
    chat_and_capture(agent, "前端框架")
    hits = {m["id"]: m["hits"] for m in store.list_memories()}
    assert hits[1] == 1, "前端那条被注入了"
    assert hits[2] == 0, "后端那条没被召回,不该计数"


def test_inject_no_accumulation_across_chats(tmp_path):
    """跨轮不累积:记忆段只出现一次。"""
    store = make_store(tmp_path)
    store.add_memory("s1", "项目使用 pytest", "项目", 0.8)
    agent = make_agent([FakeMsg('["pytest"]'), FakeMsg("好的")], store)
    chat_and_capture(agent, "pytest 怎么跑")
    agent.llm.seq = [FakeMsg('["pytest"]'), FakeMsg("好的2"),
                     FakeMsg('[{"fact": "二次抽取", "category": "其他", "confidence": 0.5, "replace_id": null}]')]
    chat_and_capture(agent, "pytest 相关问题")
    assert "\n".join(m["content"] for m in agent.llm.main_request).count("已知事实(记忆):") == 1


def test_inject_budget_is_ceiling(tmp_path):
    """预算作上限:超长条目整条跳过,不截断塞进去。

    Per MemCredit:预算应该是 ceiling 而不是 quota。
    """
    store = make_store(tmp_path)
    store.add_memory("s1", "很长的记忆" * 100, "项目", 0.8)   # 500 字符
    agent = make_agent([FakeMsg('["记忆"]'), FakeMsg("好的")], store)
    chat_and_capture(agent, "记忆相关")
    block = "\n".join(m["content"] for m in agent.llm.main_request)
    idx = block.find("已知事实(记忆):")
    if idx >= 0:
        end = block.find("## 可用技能", idx)
        if end < 0:
            end = len(block)
        assert len(block[idx:end]) <= 420, "记忆段不能超过预算"


def test_inject_history_fallback(tmp_path):
    """兜底通道:抽取丢失时,问句提炼词 FTS 搜历史片段附加注入。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    store.save_history(sid, [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "数据库名定为 mydb"},
    ])
    store.add_memory(sid, "团队有三个分部", "项目", 0.8)  # 记忆不含实体
    # expand 提炼词命中历史"数据库名定为 mydb"
    agent = make_agent([FakeMsg('["数据库名"]'), FakeMsg("好的")], store)
    _, printed = chat_and_capture(agent, "数据库名叫什么?")
    content = "\n".join(m["content"] for m in agent.llm.main_request)
    assert "相关历史记录:" in content
    assert "mydb" in content
    assert "🧠 注入记忆" in printed


def test_history_fallback_excludes_already_in_context(tmp_path):
    """历史兜底不该把「本轮已要发给模型的历史」再搜回来（MIG-1 / A1.6-TC-N7 ④）。

    同 session、seq <= len(history) 的命中 = 已在 self.history 里 →
    再注入就是「把马上要发的消息又发一遍」。
    """
    store = make_store(tmp_path)
    agent = make_agent([FakeMsg('["数据库名"]'), FakeMsg("好的")], store)
    # 把这段历史写进**当前** session（agent 自己的）
    sid = agent.current_session_id
    store.save_history(sid, [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "数据库名定为 mydb"},
    ])
    agent.history = store.load_history(sid)
    ev = agent._retrieve_history_evidence("数据库名叫什么?")
    # 命中的就是当前 history 里那条 → 必须被排除（不能让下面 assertions 把 200 预算全吃掉）
    assert "mydb" not in "".join(ev)

    # 跨会话的命中仍应返回（另一 session 里的原文不是本轮已发的）
    other = store.create_session()
    store.save_history(other, [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "数据库名定为 otherdb"},
    ])
    ev2 = agent._retrieve_history_evidence("数据库名叫什么?")
    assert "otherdb" in "".join(ev2)


# ---- 旁路与 CLI ----

def test_extract_bypass_no_pollution(tmp_path):
    store = make_store(tmp_path)
    agent = make_agent([FakeMsg("这是回答")], store)
    # MIG-5.4：空库也会走历史兜底 → expand_query 会先消耗一个 LLM 调用
    agent.llm.seq = [FakeMsg('["记住"]'),            # expand_query（历史兜底）
                     FakeMsg("这是回答"),             # 回答
                     FakeMsg('[{"fact": "用户说记住了", "category": "其他", "confidence": 0.5, "replace_id": null}]')]
    out, printed = chat_and_capture(agent, "记住这句话")
    assert "已抽取 1 条事实" in printed
    assert all("fact" not in str(m.get("content", "")) for m in agent.history)
    assert len(store.list_memories()) == 1
    assert out == "这是回答"


def test_memories_cli(tmp_path):
    import main as mm
    store = make_store(tmp_path)
    store.add_memory("s1", "用户偏好中文", "偏好", 0.9)
    lines = mm.handle_memories_command("/memories", store)
    assert any("用户偏好中文" in l for l in lines)
    mid = store.list_memories()[0]["id"]
    assert mm.handle_memories_command(f"/memories del {mid}", store)[0].startswith("已删除记忆")
    assert mm.handle_memories_command("/memories", store)[0].startswith("🧠 (暂无")
    assert mm.handle_memories_command("/memories del abc", store)[0].startswith("用法")
    assert "不存在" in mm.handle_memories_command("/memories del 999", store)[0]


# ---- MIG-2:召回与注入分开（A1.5-IF2-5 / IF2-6）----

def test_recall_memories_does_not_inject(tmp_path):
    """recall_memories 只「取数据」，不碰 history（注入是另一件事）。"""
    store = make_store(tmp_path)
    store.add_memory("s1", "团队用 Python 开发", "项目", 0.8)
    agent = make_agent([FakeMsg("ok")], store)
    before = [dict(m) for m in agent.history]
    res = agent.recall_memories("Python")
    assert res["sel"].picked, "应当召回命中"
    assert agent.history == before, "recall 不得改 history"


def test_inject_memories_uses_recall_result(tmp_path):
    """_inject_memories 走 recall_memories：换掉召回结果 → 注入随之变（解耦）。"""
    store = make_store(tmp_path)
    store.add_memory("s1", "团队用 Python 开发", "项目", 0.8)
    agent = make_agent([FakeMsg("ok")], store)
    agent._inject_memories("Python")
    assert "团队用 Python 开发" in agent.history[0]["content"]
    # 换成「不召回」——注入段就没了
    agent._strip_memory_block()
    agent.recall_memories = lambda q: {"sel": memory_select.Selection(),
                                      "hist_lines": [], "mems_count": 0}
    agent._inject_memories("Python")
    assert "团队用 Python 开发" not in agent.history[0]["content"]


# ---- MIG-4: 抽取产出 A1.3 的 Memory（语义类型 / 约束 / 证据）+ Event ----

def test_mig4_parse_semantic_type_and_constraints():
    """parse_facts_response 解析 semantic_type / constraints（不认识 → fact 兜底）。"""
    out = parse_facts_response(
        '[{"fact": "用户打算下月上线", "semantic_type": "plan",'
        ' "constraints": "下个月", "category": "项目"}]')
    assert out[0]["semantic_type"] == "plan"
    assert out[0]["constraints"] == "下个月"
    # 不给 / 不认识 → 兜底 fact
    out2 = parse_facts_response('[{"fact": "x", "semantic_type": "乱写"}]')
    assert out2[0]["semantic_type"] == "fact"
    assert out2[0]["constraints"] == ""


def test_mig4_add_memory_roundtrip(tmp_path):
    """add_memory 存 semantic_type/constraints；list_memories 带回来。"""
    store = make_store(tmp_path)
    mid = store.add_memory("s1", "周末不加班", "偏好", 0.9,
                           semantic_type="preference", constraints="不")
    m = [x for x in store.list_memories() if x["id"] == mid][0]
    assert m["semantic_type"] == "preference"
    assert m["constraints"] == "不"


def test_mig4_extract_writes_event_and_evidence(tmp_path):
    """extract_from_history 落一条 Event + 每条记忆一条 Evidence 指向它。"""
    store = make_store(tmp_path)
    log = os.path.join(tmp_path, "m.jsonl")
    llm = SeqLLM([FakeMsg(
        '[{"fact": "用户用 Python 不用 Java", "category": "项目",'
        ' "source": "user_said", "confidence": 0.9, "replace_id": null,'
        ' "semantic_type": "preference", "constraints": ""},'
        ' {"fact": "团队都是 Python", "category": "项目",'
        ' "source": "user_said", "confidence": 0.8, "replace_id": null,'
        ' "semantic_type": "fact", "constraints": ""}]')])
    ext = MemoryExtractor(llm, store, log)
    n, c = ext.extract_from_history(
        [{"role": "user", "content": "我以后用 Python 不用 Java 了，因为团队都是 Python"}],
        "s1")
    assert n == 2, (n, c)
    mems = store.list_memories()
    assert len(mems) == 2
    evs = {m["id"]: store.list_evidence(m["id"]) for m in mems}
    for m in mems:
        assert len(evs[m["id"]]) >= 1, "每条记忆至少有 1 条证据"
        e = evs[m["id"]][0]
        assert e["event_id"] is not None
        assert e["kind"] == "inferred"  # 拆分和改写不能仅凭来源直接确认
        assert m["state"] == "inferred"
    # 1:N —— 两条记忆指向同一个 Event（OBJ1-3）
    eids = {evs[m["id"]][0]["event_id"] for m in mems}
    assert len(eids) == 1
    # 语义类型落库
    assert {m["semantic_type"] for m in mems} == {"preference", "fact"}


# ---- 功能等价验收：改造前后用户看到的一样（教训 4：范围/位置要单独有判据）----

def test_mig1_fallback_keeps_everything_not_in_context(tmp_path):
    """功能等价(MIG-1)：**只**滤掉「已在 context 里」的，其余历史兜底结果一律照旧。

    test_history_fallback_excludes_already_in_context 只证明了「该滤的滤了」；
    这条证明「不该滤的没被误伤」——否则「修 bug」就变成了「把兜底弄没了」。
    """
    store = make_store(tmp_path)
    agent = make_agent([FakeMsg('["数据库名"]'), FakeMsg("好的")], store)
    # 当前 session 的 history：只有 1 条 user
    sid = agent.current_session_id
    store.save_history(sid, [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "数据库名定为 mydb"},
    ])
    agent.history = store.load_history(sid)          # len == 2 → seq<=2 被排除
    # 另一个 session（跨会话 → 不该被滤）
    other = store.create_session()
    store.save_history(other, [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "数据库名定为 otherdb"},
    ])
    ev = agent._retrieve_history_evidence("数据库名叫什么?")
    joined = "".join(ev)
    assert "mydb" not in joined, "已在 context 里的应被排除"
    assert "otherdb" in joined, "跨会话的不该被误伤（功能等价）"
    # 跨会话那条也要跟改造前一样带 "- " 前缀（输出格式没变）
    assert any(l.startswith("- ") and "otherdb" in l for l in ev)


def test_mig4_old_format_llm_reply_still_works(tmp_path):
    """功能等价(MIG-4)：**老格式**（没有 semantic_type / constraints）的 LLM 回包照样能用。

    EXTRACT_PROMPT 加了 2 个字段，但真实模型可能仍按老格式回（或漏字段）——
    这时必须与改造前完全一样：抽到、存下、字段取默认、不报错。
    """
    store = make_store(tmp_path)
    log = os.path.join(tmp_path, "m.jsonl")
    old_reply = ('[{"fact": "用户用 FastAPI", "category": "技术", '
                 '"source": "user_said", "confidence": 0.9, "replace_id": null}]')
    ext = MemoryExtractor(SeqLLM([FakeMsg(old_reply)]), store, log)
    n, c = ext.extract_from_history(
        [{"role": "user", "content": "后端用 FastAPI"}], "s1")
    assert (n, c) == (1, 0), "老格式回包必须照样抽到 1 条"
    m = store.list_memories()[0]
    assert m["fact"] == "用户用 FastAPI"
    assert m["category"] == "技术"
    assert m["source"] == "user_said"
    assert m["confidence"] == 0.9
    # 新字段走默认（不是 None、不报错）
    assert m["semantic_type"] == "fact"
    assert m["constraints"] == ""


# ---- MIG-5: 检索带状态 / 带证据 / lifecycle 过滤（A1.6-TC-N2 / TC-N7）----

def test_source_alone_does_not_confirm(tmp_path):
    """A1.3 OBJ-5：来源声明本身不能确认事实。"""
    store = make_store(tmp_path)
    s1 = store.add_memory("s1", "用户说用 Rust", "技术", 0.9, source="user_said")
    s2 = store.add_memory("s1", "模型推断的路线", "技术", 0.6, source="model_inferred")
    mems = {m["id"]: m for m in store.list_memories()}
    assert mems[s1]["state"] == "inferred"
    assert mems[s2]["state"] == "inferred"
    assert mems[s1]["lifecycle"] == "active"


def test_mig5_candidate_carries_state_and_evidence(tmp_path):
    """检索结果带 state + 证据（A1.5 IF-2-C2/C3 / A1.6-TC-N2）。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    mid = store.add_memory("s1", "前端框架用 Vue", "项目", 0.9, source="user_said")
    ev = store.add_event("s1", "用户说前端用 Vue", kind="message")
    store.add_evidence(mid, ev, snippet="前端用 Vue", kind="direct")

    ms = MemorySubsystem(store)
    res = ms.retrieve(MemoryQuery(query="前端框架"))
    picked = res["sel"].picked
    assert picked, "应当召回命中"
    c = picked[0]
    assert c.state == "inferred"  # 手工添加片段不会自动确认
    assert c.evidence, "候选要带证据（IF-2-C2）"
    assert c.evidence[0]["event_id"] == ev


def test_mig5_lifecycle_filters_out_non_active(tmp_path):
    """A1.3 OBJ-5：非 active（历史/失效/待确认）的不参与当前检索召回。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    live = store.add_memory("s1", "当前有效：前端用 Vue", "项目", 0.9, source="user_said")
    dead = store.add_memory("s1", "已失效：前端用 Angular", "项目", 0.9,
                            source="user_said", lifecycle="invalid")
    ms = MemorySubsystem(store)
    res = ms.retrieve(MemoryQuery(query="前端"))
    ids = [c.id for c in res["sel"].picked]
    assert live in ids
    assert dead not in ids, "失效的（lifecycle=invalid）不该被召回"
    # 丢弃理由里应能看到「非当前」
    reasons = res["sel"].reason_summary()
    assert reasons.get("非当前", 0) >= 1, reasons


# ---- MIG-5.1: 来源不冒充 + 证据不能循环自证（2026-12-18）----

def test_mig51_category_does_not_upgrade_source(tmp_path):
    """MIG-5.1：category=偏好 不能把 model_inferred 升成 user_said（不再冒充用户）。

    旧规则：category=偏好 → 强制 user_said → state=confirmed → evidence=direct。
    现在：category 不参与 source 判定；模型推断就还是 model_inferred。
    """
    store = make_store(tmp_path)
    log = os.path.join(tmp_path, "m.jsonl")
    llm = SeqLLM([FakeMsg(
        '[{"fact": "用户喜欢 Rust", "category": "偏好",'
        ' "source": "model_inferred", "confidence": 0.7, "replace_id": null}]')])
    ext = MemoryExtractor(llm, store, log)
    n, c = ext.extract_from_history(
        [{"role": "user", "content": "聊聊编程语言吧"}], "s1")
    assert n == 1
    m = store.list_memories()[0]
    assert m["source"] == "model_inferred", "模型推断不能因 category=偏号变成 user_said"
    assert m["state"] == "inferred", "source=model_inferred → state 应为 inferred"


def test_mig51_evidence_snippet_comes_from_user_text(tmp_path):
    """MIG-5.1：evidence 的 snippet 取自**用户原文**，不是模型提炼的 fact（防循环自证）。"""
    store = make_store(tmp_path)
    log = os.path.join(tmp_path, "m.jsonl")
    llm = SeqLLM([FakeMsg(
        '[{"fact": "用户偏好 Python 而非 Java", "category": "项目",'
        ' "source": "user_said", "confidence": 0.9, "replace_id": null}]')])
    ext = MemoryExtractor(llm, store, log)
    user_line = "我以后用 Python 不用 Java 了，因为团队都是 Python"
    ext.extract_from_history([{"role": "user", "content": user_line}], "s1")
    m = store.list_memories()[0]
    ev = store.list_evidence(m["id"])
    assert ev, "应有证据"
    snip = ev[0]["snippet"]
    assert "我以后用 Python" in snip or "Python" in snip, snip
    assert snip != m["fact"][:80], "snippet 不该等于模型提炼的 fact"


def test_mig51_no_user_text_no_direct_evidence(tmp_path):
    """MIG-5.1：**没有用户原文**佐证 → 不能算 direct 证据（哪怕 source 声称 user_said）。"""
    store = make_store(tmp_path)
    log = os.path.join(tmp_path, "m.jsonl")
    llm = SeqLLM([FakeMsg(
        '[{"fact": "用户喜欢 Rust", "category": "技术",'
        ' "source": "user_said", "confidence": 0.9, "replace_id": null}]')])
    ext = MemoryExtractor(llm, store, log)
    # history 里用户根本没提 Rust（只有一句闲聊）
    ext.extract_from_history(
        [{"role": "user", "content": "今天天气不错"}], "s1")
    m = store.list_memories()[0]
    ev = store.list_evidence(m["id"])
    assert ev
    assert ev[0]["kind"] == "inferred", "用户原文里找不到佐证 → 不能算 direct"


# ---- MIG-5.2: FLOW-3 最小实现（推断不覆盖确认 / 版本 / 不自动恢复）----

def test_mig52_inferred_cannot_overwrite_confirmed(tmp_path):
    """A1.3-OBJ5-1：推断不得静默覆盖确认。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    m = store.add_memory(sid, "I prefer Python", "技术", 0.9, source="user_said", state="confirmed")
    assert store.list_memories()[0]["state"] == "confirmed"
    # 模型推断想 replace 它
    got = store.add_memory(sid, "I prefer Rust", "技术", 0.7,
                           replace_id=m, source="model_inferred")
    assert got is None, "拒绝不能返回成功的 ID"
    mem = store.list_memories()[0]
    assert mem["fact"] == "I prefer Python", "确认的事实不该被推断覆盖"
    assert mem["state"] == "confirmed"


def test_mig52_replace_creates_new_version_keeps_old(tmp_path):
    """A1.3-OBJ4-1/2：覆盖=新版本；旧版本保留（可追溯）。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    m = store.add_memory(sid, "v1 事实", "技术", 0.8, source="user_said")
    vs1 = store.list_versions(m)
    assert len(vs1) == 1 and vs1[0]["fact"] == "v1 事实"
    store.add_memory(sid, "v2 事实", "技术", 0.8, replace_id=m, source="user_said")
    vs = store.list_versions(m)
    assert len(vs) == 2
    assert vs[0]["fact"] == "v1 事实" and vs[0]["lifecycle"] == "historical"
    assert vs[0]["superseded_by"] == vs[1]["id"]
    assert vs[1]["fact"] == "v2 事实" and vs[1]["lifecycle"] == "active"
    # 当前版本 = 最新那条
    assert store.current_version_id(m) == vs[1]["id"]


def test_mig52_invalid_not_auto_revived(tmp_path):
    """A1.3-OBJ5-3：invalid/historical 的记忆，普通 replace 不得自动恢复 active。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    m = store.add_memory(sid, "已失效的事实", "技术", 0.8,
                         source="user_said", lifecycle="invalid")
    store.add_memory(sid, "新的说法", "技术", 0.8, replace_id=m,
                     source="user_said")
    mem = store.list_memories()[0]
    assert mem["lifecycle"] == "invalid", "不得自动恢复成 active"


# ---- MIG-5.3: 证据绑版本 ----

def test_mig53_evidence_bound_to_version(tmp_path):
    """A1.3-OBJ2-1 / OBJ4-2：evidence 绑到**版本**（不是只绑 memory_id）。"""
    store = make_store(tmp_path)
    log = os.path.join(tmp_path, "m.jsonl")
    llm = SeqLLM([FakeMsg(
        '[{"fact": "用户用 Python", "category": "项目",'
        ' "source": "user_said", "confidence": 0.9, "replace_id": null}]')])
    ext = MemoryExtractor(llm, store, log)
    ext.extract_from_history([{"role": "user", "content": "我用 Python"}], "s1")
    m = store.list_memories()[0]
    ev = store.list_evidence(m["id"])
    assert ev and ev[0]["version_id"] is not None, ev
    assert ev[0]["version_id"] == store.current_version_id(m["id"])


def test_mig53_evidence_filters_by_version(tmp_path):
    """list_evidence(version_id=...) 只看该版本的证据。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    m = store.add_memory(sid, "v1", "技术", 0.8, source="user_said")
    v1 = store.current_version_id(m)
    e = store.add_event(sid, "ev1", kind="message")
    store.add_evidence(m, e, snippet="s1", kind="direct", version_id=v1)
    store.add_memory(sid, "v2", "技术", 0.8, replace_id=m, source="user_said")
    v2 = store.current_version_id(m)
    assert v2 != v1
    store.add_evidence(m, e, snippet="s2", kind="direct", version_id=v2)
    evs_all = store.list_evidence(m)
    assert len(evs_all) == 2
    assert len(store.list_evidence(m, version_id=v1)) == 1
    assert store.list_evidence(m, version_id=v1)[0]["snippet"] == "s1"
    assert store.list_evidence(m, version_id=v2)[0]["snippet"] == "s2"


# ---- MIG-5.4: 空库不跳过历史兜底 + 写入走门面 + store 参数收口 ----

def test_mig54_empty_store_still_runs_history_fallback(tmp_path):
    """空记忆库（抽取器一条都没抽到）→ **仍**走历史兜底（不是早退）。

    旧实现 if not mems: return —— 连 _history_evidence 都不跑。
    恰恰在「记忆库是空的」时，历史兜底最有价值。
    """
    store = make_store(tmp_path)
    # 库里有 message（历史），但 memories 是空的
    sid = store.create_session()
    store.save_history(sid, [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "数据库名定为 mydb"},
    ])
    from memory_subsystem import MemoryQuery, MemorySubsystem
    ms = MemorySubsystem(store)
    # 用 stub expander 避免 LLM
    class _Exp:
        def expand_query(self, q):
            return ["数据库名"]
    res = ms.retrieve(MemoryQuery(query="数据库名叫什么?"), store=store,
                      memory_extractor=_Exp())
    assert res["mems_count"] == 0, "记忆库应为空"
    assert res["hist_lines"], "空库时历史兜底仍应返回命中"
    assert "mydb" in "".join(res["hist_lines"])


def test_mig54_core_write_goes_through_facade(tmp_path):
    """core._extract_memories 走门面 ingest（不是直调 memory_extractor）。

    修过一次：初版测试直接调 ingest（等于没测 core 的调用路径）——
    变异「core 改回直调 extractor」时它照样绿。现在真的调 _extract_memories。
    """
    store = make_store(tmp_path)
    agent = make_agent([FakeMsg("这是回答")], store)
    called = {"ingest": 0, "extractor": 0}
    orig_ingest = agent.memory_subsystem.ingest
    orig_extract = agent.memory_extractor.extract_from_history

    def _spy_ingest(*a, **kw):
        called["ingest"] += 1
        return orig_ingest(*a, **kw)

    def _spy_extract(*a, **kw):
        called["extractor"] += 1
        return orig_extract(*a, **kw)

    agent.memory_subsystem.ingest = _spy_ingest
    agent.memory_extractor.extract_from_history = _spy_extract
    agent._extract_memories()
    assert called["ingest"] == 1, "应经门面 ingest"
    assert called["extractor"] == 1, "ingest 内部会调 extractor"


def test_mig54_ingest_passes_store_down(tmp_path):
    """ingest 的 store 参数要真的传给 extract_from_history（不再是摆设）。"""
    store = make_store(tmp_path)
    got = {}

    class _Ext:
        def extract_from_history(self, history, session_id, store=None):
            got["store"] = store
            return 0, 0

    from memory_subsystem import MemorySubsystem
    ms = MemorySubsystem(store, memory_extractor=_Ext())
    ms.ingest([], "s1", store=store)
    assert got["store"] is store, "ingest(store=...) 要传到 extract_from_history"
