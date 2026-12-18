"""Memory Subsystem 业务验收用例（A1.6 的 25 条 TC → 测试）— 按 MIG-5.4 写

每条对应 A4.2 里的一条 `A1.6-TC-*`。**只写当前实现真能通过的**；
还没实现的（治理/实体关系/主动认知…）继续留在 A4.2 的 PENDING 里。

SDD: A1.6-TC-*
"""
import os

import pytest

from memory import MemoryExtractor
from memory_subsystem import MemoryQuery, MemorySubsystem
from session_store import SessionStore

pytestmark = pytest.mark.core


def make_store(tmp_path):
    return SessionStore(os.path.join(tmp_path, "acc.db"))


class FakeMsg:
    def __init__(self, content=""):
        self.content = content


class SeqLLM:
    def __init__(self, seq):
        self.seq = list(seq)

    def chat(self, messages=None, **kw):
        return self.seq.pop(0)


def _extract(store, facts_json, user_text, session_id="s1", log=None):
    llm = SeqLLM([FakeMsg(facts_json)])
    ext = MemoryExtractor(llm, store, log or os.path.join(
        str(store.db_path) + ".log"))
    return ext.extract_from_history(
        [{"role": "user", "content": user_text}], session_id)


# ---------------- 正常流程 ----------------

def test_a1_6_tc_n1(tmp_path):
    """A1.6-TC-N1 一条对话 → 一条记忆（全链路）：有 Event、拆≥2、带语义类型+证据。"""
    store = make_store(tmp_path)
    facts = ('[{"fact": "用户以后用 Python", "category": "技术",'
             ' "source": "user_said", "confidence": 0.9, "replace_id": null,'
             ' "semantic_type": "preference", "constraints": ""},'
             ' {"fact": "团队都是 Python", "category": "技术",'
             ' "source": "user_said", "confidence": 0.8, "replace_id": null,'
             ' "semantic_type": "fact", "constraints": ""}]')
    n, _ = _extract(store, facts, "我以后用 Python 不用 Java 了，因为团队都是 Python")
    assert n == 2, "应拆成 ≥2 条"
    mems = store.list_memories()
    assert len(mems) == 2
    assert {m["semantic_type"] for m in mems} == {"preference", "fact"}
    for m in mems:
        ev = store.list_evidence(m["id"])
        assert ev and ev[0]["event_id"] is not None, "每条都有证据指向 Event"
    # ④ 检索时能查到「偏好层：用 Python」（不是把两句糊一起）
    ms = MemorySubsystem(store)
    res = ms.retrieve(MemoryQuery(query="Python"))
    facts = [c.fact for c in res["sel"].picked]
    assert any("Python" in f for f in facts), facts
    assert any(c.semantic_type == "preference" for c in res["sel"].picked)


def test_a1_6_tc_n2(tmp_path):
    """A1.6-TC-N2 检索带证据、区分状态。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    mid = store.add_memory(sid, "用户用 Python", "技术", 0.9, source="user_said")
    ev = store.add_event(sid, "用户说用 Python", kind="message")
    store.add_evidence(mid, ev, snippet="用 Python", kind="direct",
                       version_id=store.current_version_id(mid))
    ms = MemorySubsystem(store)
    res = ms.retrieve(MemoryQuery(query="Python"))
    picked = res["sel"].picked
    assert picked
    c = picked[0]
    assert c.state == "confirmed"
    assert c.evidence, "带证据"


def test_a1_6_tc_n3(tmp_path):
    """A1.6-TC-N3 一个事件 → 多条记忆（1:N）：3 条都指向同一 Event。"""
    store = make_store(tmp_path)
    facts = ('[{"fact": "A事项", "category": "项目", "source": "user_said",'
             ' "confidence": 0.8, "replace_id": null},'
             ' {"fact": "B事项", "category": "项目", "source": "user_said",'
             ' "confidence": 0.8, "replace_id": null},'
             ' {"fact": "C事项", "category": "项目", "source": "user_said",'
             ' "confidence": 0.8, "replace_id": null}]')
    _extract(store, facts, "A事项 B事项 C事项 都要记住")
    mems = store.list_memories()
    assert len(mems) == 3
    eids = {store.list_evidence(m["id"])[0]["event_id"] for m in mems}
    assert len(eids) == 1, "3 条记忆应指向同一个 Event"


def test_a1_6_tc_n4(tmp_path):
    """A1.6-TC-N4 从记忆追到原始证据：能追到 Event 的原文片段。"""
    store = make_store(tmp_path)
    _extract(store, '[{"fact": "用户用 Python", "category": "技术",'
                    ' "source": "user_said", "confidence": 0.9,'
                    ' "replace_id": null}]',
             "我以后用 Python 不用 Java")
    m = store.list_memories()[0]
    ev = store.list_evidence(m["id"])[0]
    # 证据要能追到 Event（有 event_id），snippet 不是空
    assert ev["event_id"] is not None
    assert ev["snippet"].strip()


def test_a1_6_tc_n7(tmp_path):
    """A1.6-TC-N7 检索：跨会话跨来源 + 带证据 + 有边界（已实现的部分）。"""
    store = make_store(tmp_path)
    sid1 = store.create_session()
    sid2 = store.create_session()
    m1 = store.add_memory(sid1, "前端框架用 Vue", "项目", 0.9, source="user_said")
    m2 = store.add_memory(sid2, "后端框架用 FastAPI", "技术", 0.9,
                          source="user_said")
    ms = MemorySubsystem(store)
    res = ms.retrieve(MemoryQuery(query="框架"))
    ids = {c.id for c in res["sel"].picked}
    assert m1 in ids and m2 in ids, "跨会话要能一起检索到"
    for c in res["sel"].picked:
        assert c.state in ("confirmed", "inferred"), "能区分状态"
        assert c.evidence is not None, "带证据字段"


# ---------------- 边界错误 ----------------

def test_a1_6_tc_b1(tmp_path):
    """A1.6-TC-B1 来源不明的信息 → 不扮成确认事实。"""
    store = make_store(tmp_path)
    _extract(store, '[{"fact": "来源不明的说法", "category": "技术",'
                    ' "source": "unknown", "confidence": 0.5,'
                    ' "replace_id": null}]',
             "随便聊聊")
    m = store.list_memories()[0]
    assert m["state"] != "confirmed", "来源不明不得 Confirmed"


def test_a1_6_tc_b3(tmp_path):
    """A1.6-TC-B3 计划不能记成已完成：semantic_type=plan。"""
    store = make_store(tmp_path)
    _extract(store, '[{"fact": "用户打算下个月做 X", "category": "项目",'
                    ' "source": "user_said", "confidence": 0.8,'
                    ' "replace_id": null, "semantic_type": "plan"}]',
             "我打算下个月做 X")
    m = store.list_memories()[0]
    assert m["semantic_type"] == "plan"


def test_a1_6_tc_b5(tmp_path):
    """A1.6-TC-B5 否定/条件不能丢（constraints 存下来）。"""
    store = make_store(tmp_path)
    _extract(store, '[{"fact": "周末不加班", "category": "偏好",'
                    ' "source": "user_said", "confidence": 0.9,'
                    ' "replace_id": null, "constraints": "周末不加班"}]',
             "周末不加班")
    m = store.list_memories()[0]
    assert "不" in m["constraints"], "否定要留在 constraints"


# ---------------- 冲突 / 长期演化 ----------------

def test_a1_6_tc_c3(tmp_path):
    """A1.6-TC-C3 推断不能覆盖确认。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    m = store.add_memory(sid, "用户说用 Rust", "技术", 0.9, source="user_said")
    store.add_memory(sid, "可能改用 Python", "技术", 0.6,
                     replace_id=m, source="model_inferred")
    mm = [x for x in store.list_memories() if x["id"] == m][0]
    assert mm["fact"] == "用户说用 Rust", "确认不被推断覆盖"


def test_a1_6_tc_l1(tmp_path):
    """A1.6-TC-L1 更新不无痕覆盖：旧版都在。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    m = store.add_memory(sid, "v1", "技术", 0.8, source="user_said")
    store.add_memory(sid, "v2", "技术", 0.8, replace_id=m, source="user_said")
    store.add_memory(sid, "v3", "技术", 0.8, replace_id=m, source="user_said")
    vs = store.list_versions(m)
    assert [v["fact"] for v in vs] == ["v1", "v2", "v3"], "旧版都在"


def test_a1_6_tc_l4(tmp_path):
    """A1.6-TC-L4 失效 / 重新生效：失效的不返回（检索能区分）。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    live = store.add_memory(sid, "现行：用 Vue", "项目", 0.9, source="user_said")
    dead = store.add_memory(sid, "已失效：用 Angular", "项目", 0.9,
                            source="user_said", lifecycle="invalid")
    ms = MemorySubsystem(store)
    res = ms.retrieve(MemoryQuery(query="用"))
    ids = [c.id for c in res["sel"].picked]
    assert live in ids
    assert dead not in ids, "失效的不该被检索返回"


# ---------------- 容量治理（G1~G3） — MIG-6 ----------------

def test_a1_6_tc_g1(tmp_path):
    """A1.6-TC-G1 三个动作结果不一样：降级可恢复 / 归档可访问不检索 / 遗忘真删。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    a = store.add_memory(sid, "前端框架用 Vue", "项目", 0.9, source="user_said")
    b = store.add_memory(sid, "后端框架用 FastAPI", "项目", 0.9, source="user_said")
    c = store.add_memory(sid, "数据库用 SQLite", "项目", 0.9, source="user_said")

    assert store.govern_evict(a, actor="test", reason="容量") is True
    assert store.govern_archive(b, actor="test", reason="不常用") is True
    assert store.govern_forget(c, actor="test", reason="过期") is True

    mems = {m["id"]: m for m in store.list_memories()}
    assert a in mems and mems[a]["lifecycle"] == "evicted", "降级=移出活跃（还在）"
    assert b in mems and mems[b]["lifecycle"] == "archived", "归档=保留（还在，可访问）"
    assert c not in mems, "遗忘=真删"

    # 检索默认只返回 active（降级/归档都不召回）
    ms = MemorySubsystem(store)
    ids = {x.id for x in ms.retrieve(MemoryQuery(query="框架"))["sel"].picked}
    assert a not in ids and b not in ids

    # 降级可恢复
    assert store.restore_memory(a, actor="test") is True
    assert {m["id"]: m for m in store.list_memories()}[a]["lifecycle"] == "active"


def test_a1_6_tc_g2(tmp_path):
    """A1.6-TC-G2 删的时候要管连带：遗忘 → 指向它的 evidence/version 也清掉。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    m = store.add_memory(sid, "要遗忘的事实", "项目", 0.9, source="user_said")
    ev = store.add_event(sid, "用户说过这件事", kind="message")
    store.add_evidence(m, ev, snippet="用户说过", kind="direct",
                       version_id=store.current_version_id(m))
    assert store.list_evidence(m), "删前应当有证据"

    store.govern_forget(m)
    assert store.list_evidence(m) == [], "删后 evidence 不能还在"
    assert store.list_versions(m) == [], "删后 version 也不能留孤儿"


def test_a1_6_tc_g3(tmp_path):
    """A1.6-TC-G3 治理可审计 + P0 没被手滑删。"""
    store = make_store(tmp_path)
    sid = store.create_session()
    m = store.add_memory(sid, "核心事实（P0）", "项目", 0.9,
                         source="user_said", priority="P0")
    assert store.list_memories()[0]["priority"] == "P0"

    store.govern_evict(m, actor="curator", reason="低频")
    acts = store.list_governance_actions(m)
    assert len(acts) == 1
    a = acts[0]
    assert a["action"] == "evict" and a["actor"] == "curator"
    assert a["reason"] == "低频" and a["created_at"]
    assert a["priority"] == "P0"

    # P0 保护：手滑 forget 被拒；force=True 才真删
    assert store.govern_forget(m, actor="test", reason="手滑") is False
    assert any(x["id"] == m for x in store.list_memories()), "P0 不该被手滑删掉"
    assert store.govern_forget(m, actor="test", reason="确认删", force=True) is True
    assert all(x["id"] != m for x in store.list_memories())
