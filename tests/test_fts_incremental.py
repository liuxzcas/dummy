"""
tests/test_fts_incremental.py — FTS 增量维护(替代每次 search 前全量重建)

============ 为什么改(2026-11-27 用户报障) ============
用户:「每次用户输入完后的处理等待时间特别长,好像是记忆、教训花的时间。」

根因:search() 前 ensure_search_index() 比较行数快照,变了就全量重建。
但**每轮对话都写 messages** → 快照每轮都变 → 每轮全量重建。
库长到 7672 条消息后单次重建 45~54 秒。11-23 那次优化(executemany)只是
把 45s 降到 23s,治不了"每轮都重建"这个结构问题。

现在:写路径(save_history)在同一事务里增量同步 FTS,并同步记快照;
search() 只在进程内第一次校验一致性(兜住"上次进程被强杀,增量写一半")。

本文件锁四件事:
1. 增量写入后能搜到新内容(功能不退)
2. 索引行数与 messages 一一对应(不重不漏)
3. 连续 search 不再触发全量重建(原始 bug 的回归锁)
4. 增量与全量重建的结果一致(两条路径不能分叉)
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from session_store import SessionStore  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini


@pytest.fixture()
def store(tmp_path):
    return SessionStore(db_path=str(tmp_path / "t.db"))


def _hist(*contents, sys_msg="系统提示"):
    out = [{"role": "system", "content": sys_msg}]
    for i, c in enumerate(contents):
        out.append({"role": "user" if i % 2 == 0 else "assistant", "content": c})
    return out


def _fts_count(store, table="fts_zh", source="message"):
    import sqlite3
    conn = sqlite3.connect(store.db_path)
    try:
        return conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE source = ?", (source,)).fetchone()[0]
    finally:
        conn.close()


def _msg_count(store):
    import sqlite3
    conn = sqlite3.connect(store.db_path)
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM messages WHERE role != 'system' "
            "AND content IS NOT NULL AND content != ''").fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------
# 功能:增量写入后立即可搜
# ---------------------------------------------------------------
def test_new_message_searchable_immediately(store):
    sid = store.create_session()
    store.save_history(sid, _hist("帮我看看绿萝的配置"))
    assert store.search("绿萝"), "刚写入的内容必须能搜到(增量同步生效)"


def test_append_message_searchable(store):
    sid = store.create_session()
    store.save_history(sid, _hist("第一句话"))
    store.save_history(sid, _hist("第一句话", "第二句提到仙人掌"))
    hits = store.search("仙人掌")
    assert hits, "追加的消息必须能搜到"


def test_system_message_not_indexed(store):
    """system 内容不进索引 —— 与全量重建的范围保持一致。"""
    sid = store.create_session()
    store.save_history(sid, _hist("普通消息", sys_msg="系统提示里有独特词藻鸫"))
    assert not store.search("鹪鸫"), "system 不该被索引"


# ---------------------------------------------------------------
# 一致性:索引行数与 messages 对齐
# ---------------------------------------------------------------
def test_index_count_matches_messages(store):
    sid = store.create_session()
    store.save_history(sid, _hist("甲", "乙", "丙"))
    assert _fts_count(store, "fts_en") == _msg_count(store) == 3
    assert _fts_count(store, "fts_zh") == _msg_count(store) == 3


def test_history_shrink_purges_index(store):
    """历史变短(压缩)时,索引尾巴必须一起清掉,不能留孤儿。"""
    sid = store.create_session()
    store.save_history(sid, _hist("一", "二", "三"))
    assert _fts_count(store) == 3
    store.save_history(sid, _hist("一"))       # 缩到 1 条
    assert _fts_count(store) == 1, "压缩后索引应只剩 1 行"
    assert _msg_count(store) == 1


def test_resave_is_idempotent(store):
    """同一份历史反复保存,索引行数不变(先删后插,幂等)。"""
    sid = store.create_session()
    h = _hist("重复保存测试")
    for _ in range(3):
        store.save_history(sid, h)
    assert _fts_count(store) == 1


def test_multiple_sessions_isolated(store):
    """多个会话各写各的,索引不串(搜到的结果必须标着正确的 session_id)。"""
    a, b = store.create_session(), store.create_session()
    store.save_history(a, _hist("甲会话提到仙人掌"))
    store.save_history(b, _hist("乙会话提到仙人掌"))
    assert _fts_count(store) == 2
    hits = store.search("仙人掌")
    assert len(hits) == 2, hits
    assert {h.get("session_id") for h in hits} == {a, b}, "两个会话的内容都要能搜到"


# ---------------------------------------------------------------
# 回归锁:不再每次 search 都全量重建
# ---------------------------------------------------------------
def test_repeated_search_does_not_rebuild(store, monkeypatch):
    """连续写历史 + search 不应触发全量重建 —— 原始 bug 的回归锁。

    旧实现:每轮写消息 → 快照变 → 下次 search 全量重建(45s)。
    现在:写路径在**同一事务**里同步 FTS 并更新快照,所以 search 时
    快照永远一致 → 一次重建都不会发生。

    注:去死 _index_checked 这道短路后本测试仍会过 —— 因为防重建靠的是
    "快照同步",不是那个布尔值。_index_checked 只是省一次 COUNT。
    """
    sid = store.create_session()
    store.save_history(sid, _hist("会触发重建的第一次"))

    calls = {"n": 0}
    real = SessionStore.rebuild_search_index

    def spy(self):
        calls["n"] += 1
        return real(self)

    monkeypatch.setattr(SessionStore, "rebuild_search_index", spy)

    store.search("测试")
    store.save_history(sid, _hist("会触发重建的第一次", "第二轮"))
    store.search("测试")
    store.search("测试")
    store.save_history(sid, _hist("会触发重建的第一次", "第二轮", "第三轮"))
    store.search("测试")

    assert calls["n"] == 0, (
        f"增量维护下不该有全量重建,实际发生 {calls['n']} 次")


# ---------------------------------------------------------------
# 两条路径不能分叉:增量结果 == 全量重建结果
# ---------------------------------------------------------------
def test_incremental_equals_full_rebuild(store):
    """增量建出来的索引,必须与全量重建的索引内容完全一致。

    否则 search 结果会随"重建时机"变化 —— 这是最隐蔽的一类 bug。
    """
    sid = store.create_session()
    for i in range(5):
        store.save_history(sid, _hist(*[f"第{j}轮内容" for j in range(i + 1)]))

    def snapshot():
        import sqlite3
        conn = sqlite3.connect(store.db_path)
        try:
            rows = conn.execute(
                "SELECT source, session_id, seq, content FROM fts_zh ORDER BY 1,2,3"
            ).fetchall()
        finally:
            conn.close()
        return sorted(rows)

    incremental = snapshot()
    store.rebuild_search_index()
    full = snapshot()
    assert incremental == full, (
        f"增量({len(incremental)} 行) 与全量({len(full)} 行) 索引不一致")


def test_memory_crud_synced_in_same_process(store):
    """同进程内 search() 之后再增/改/删记忆，立即检索必须一致。

    ensure_search_index() 在首次 search() 后会设 _index_checked=True 短路；
    写路径若不同步 FTS，同进程内新增记忆搜不到、已删记忆仍会被召回。
    """
    sid = store.create_session()
    store.search("预热")  # 触发首次校验，锁定 _index_checked=True 状态

    mid = store.add_memory(sid, "用户习惯用 pytest 跑单元测试")
    hits = store.search("单元测试", source="memory")
    assert len(hits) == 1 and hits[0]["seq"] == mid

    store.add_memory(sid, "用户习惯用 ruff 检查代码规范", replace_id=mid)
    assert not store.search("单元测试", source="memory")
    hits2 = store.search("代码规范", source="memory")
    assert len(hits2) == 1 and hits2[0]["seq"] == mid

    assert store.delete_memory(mid) is True
    assert not store.search("代码规范", source="memory")


def test_lesson_and_archive_synced_in_same_process(store):
    """同进程内 search() 之后再增/删教训与归档，立即检索必须一致。"""
    sid = store.create_session()
    store.search("预热")

    lid = store.add_lesson(sid, "修改路径前先核对绝对路径")
    lhits = store.search("绝对路径", source="lesson")
    assert len(lhits) == 1 and lhits[0]["seq"] == lid
    assert store.delete_lesson(lid) is True
    assert not store.search("绝对路径", source="lesson")

    store.archive_tool_results(sid, [{"tool_call_id": "tc1", "content": "归档日志：端口冲突 8080"}])
    ahits = store.search("端口冲突", source="archive")
    assert len(ahits) == 1
    store.archive_tool_results(sid, [{"tool_call_id": "tc1", "content": "归档日志：服务已恢复正常"}])
    assert not store.search("端口冲突", source="archive")
    assert store.search("恢复正常", source="archive")


def test_all_sources_incremental_equals_full_rebuild(store):
    """四类索引源（message / archive / memory / lesson）增量结果与全量重建必须一致。"""
    import sqlite3
    sid = store.create_session()
    store.save_history(sid, _hist("消息里的关键词：蓝莓"))
    store.archive_tool_results(sid, [{"tool_call_id": "tc1", "content": "归档里的关键词：草莓"}])
    mid = store.add_memory(sid, "记忆里的关键词：樱桃")
    store.add_memory(sid, "记忆更新后的关键词：芒果", replace_id=mid)
    store.add_lesson(sid, "教训里的关键词：葡萄")

    def snapshot():
        conn = sqlite3.connect(store.db_path)
        try:
            en = sorted(conn.execute(
                "SELECT source, session_id, seq, content FROM fts_en"
            ).fetchall())
            zh = sorted(conn.execute(
                "SELECT source, session_id, seq, content FROM fts_zh"
            ).fetchall())
            return en, zh
        finally:
            conn.close()

    inc_en, inc_zh = snapshot()
    store.rebuild_search_index()
    full_en, full_zh = snapshot()
    assert inc_en == full_en
    assert inc_zh == full_zh
