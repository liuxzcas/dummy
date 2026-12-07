"""
tests/test_search_index_gate.py — FTS 索引的"脏才重建"门控

背景(2026-11-23):
原实现里 search() 每次都无条件 rebuild_search_index()。库长到 4800+ 行后
单次重建 ~22 秒,而 core 每轮注入记忆 + 教训要调 2 次 search → 每轮白烧 44 秒。
实测两条用例因此各慢 45 秒(浪费 62% 的全量测试时长)。

本文件锁住三件事:
1. 行数没变时 search() **不重建**(这是提速的来源)
2. 行数变了必定重建(索引不能静默过期)
3. UPDATE 改了内容但行数不变时,mark_index_dirty() 能强制重建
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


def _add_message(store, sid, seq, content, role="user"):
    """直接写 messages 表 —— 走 store 的公开方法会同时写索引,测不到门控。"""
    import json
    import sqlite3
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute(
            "INSERT INTO messages (session_id, sequence, role, content, payload, created_at) "
            "VALUES (?,?,?,?,?, datetime('now'))",
            (sid, seq, role, content, json.dumps({"role": role, "content": content})),
        )
        conn.commit()
    finally:
        conn.close()


def test_first_search_builds_once(store):
    """首次搜索必须建一次索引(否则搜不到东西)。"""
    _add_message(store, "s1", 1, "压缩策略讨论")
    assert store.ensure_search_index() is True


def test_second_search_does_not_rebuild(store):
    """行数没变 → 不重建。这是提速的关键断言。"""
    _add_message(store, "s1", 1, "压缩策略讨论")
    store.ensure_search_index()                 # 首次建
    assert store.ensure_search_index() is False  # 第二次必须跳过


def test_new_row_triggers_rebuild(store):
    """绕过写路径直接改 messages(模拟上次进程被强杀)→ 启动时校验必须重建。

    ============ 为什么改成"重新实例化"(2026-11-27) ============
    旧测试用 _add_message 直接插 messages,然后断言 ensure_search_index 返回 True。
    但正常写路径(save_history)现在会**同步 FTS**,所以"写一条就要重建"这个
    前提已不成立 —— 它在测试里成立,只因为 _add_message 绕过了写路径。

    真正需要兜底的场景是:**进程被强杀,只写了一半**。那时快照与实际不符,
    下次启动第一次 search 必须发现并重建。用新实例模拟这个启动时刻。
    """
    _add_message(store, "s1", 1, "压缩策略讨论")
    store.ensure_search_index()
    # 绕写路径偷插一条(模拟崩溃留下的不一致)
    _add_message(store, "s1", 2, "崩溃前写了一半的消息")

    fresh = SessionStore(db_path=store.db_path)      # 新进程启动
    assert fresh.ensure_search_index() is True, "快照不符时必须重建"


def test_new_message_is_searchable_after_rebuild(store):
    """端到端:新增内容能搜到。

    ============ 2026-12-07 改 ============
    原写法在同一个 store 实例上插入后直接搜。旧实现能过,是因为中文 2 字
    查询(如"绿萝")走 LIKE 兜底,**直接查 messages 表**,不依赖索引。

    现在中文统一走分词后的 FTS 索引,没有兜底路径了 —— 绕过写路径偷插的数据
    必须先重建索引才可见。所以这里改成"新进程启动"场景,符合本文件测的
    "行数变了必定重建"这个契约。
    """
    _add_message(store, "s1", 1, "压缩策略讨论")
    store.search("压缩")
    _add_message(store, "s1", 2, "索引重建后应该能搜到绿萝")

    fresh = SessionStore(db_path=store.db_path)      # 新进程:会校验并重建
    hits = fresh.search("绿萝")
    assert any("绿萝" in h["snippet"] for h in hits), hits


def test_mark_dirty_forces_rebuild(store):
    """行数不变但内容变了(UPDATE 路径) → 靠显式标脏,启动时校验必须重建。

    同样是"新进程启动"场景:显式标脏是永久的(meta 里 fts_dirty='1'),
    新实例第一次 search 会看到它并重建。
    """
    _add_message(store, "s1", 1, "旧的事实内容")
    store.ensure_search_index()
    assert store.ensure_search_index() is False
    store.mark_index_dirty()

    fresh = SessionStore(db_path=store.db_path)
    assert fresh.ensure_search_index() is True, "标脏后必须重建"


def test_snapshot_is_recorded(store):
    """重建后必须留下快照,否则下次永远重建。"""
    import sqlite3
    _add_message(store, "s1", 1, "abc")
    store.ensure_search_index()
    conn = sqlite3.connect(store.db_path)
    try:
        v = conn.execute("SELECT v FROM meta WHERE k='fts_snapshot'").fetchone()
    finally:
        conn.close()
    assert v and v[0] == "1,0,0,0", v      # messages=1, 其余 0


def test_index_counts_match_sources(store):
    """索引行数必须与源表一致 —— executemany 改造后语义不能变。"""
    import sqlite3
    for i in range(3):
        _add_message(store, "s1", i + 1, f"内容{i}")
    store.ensure_search_index()
    conn = sqlite3.connect(store.db_path)
    try:
        for table in ("fts_en", "fts_zh"):
            n = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE source='message'"
            ).fetchone()[0]
            assert n == 3, (table, n)
    finally:
        conn.close()
