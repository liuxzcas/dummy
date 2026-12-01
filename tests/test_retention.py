"""
tests/test_retention.py — 会话历史的体积治理(归档 + 冷备份清理)

============ 为什么需要(2026-11-27) ============
session.db 596 MB,文本只有 28 MB —— 差额是 FTS trigram 索引膨胀。
11 月一个月就写了 5407 条消息,按此速度一年到 GB 级。

============ 本文件锁的几条不可妥协的约束 ============
1. **按 session 整体归档** —— 绝不按消息时间删单条,否则 tool_calls 与 tool
   回复的配对被打断,resume 时报 400。
2. **正在使用的会话不动** —— 锁未过期的跳过。
3. **dry-run 不改数据** —— 先出计划让人看,不能黑盒删历史。
4. **归档不是删除** —— 数据必须能在归档库里找回来。
5. **归档后索引不能留幽灵** —— 删了 messages 却留着 FTS 行,搜索会返回
   指向不存在消息的结果。
"""

import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import retention  # noqa: E402
from session_store import SessionStore  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


@pytest.fixture()
def store(tmp_path):
    return SessionStore(db_path=str(tmp_path / "t.db"))


def _mk_session(store, days_ago: int, msgs: list[tuple[str, str]], nid=None):
    """建一个会话,把它创建时间改到 days_ago 天前,并写入给定消息。

    created_at 是保留策略的唯一依据,所以必须能控制它 ——
    直接 UPDATE 比等真实时间流逝现实。
    """
    sid = store.create_session()
    created = (NOW - timedelta(days=days_ago)).replace(microsecond=0).isoformat()
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute("UPDATE sessions SET created_at = ?, updated_at = ? WHERE id = ?",
                     (created, created, sid))
        conn.commit()
    finally:
        conn.close()
    store.save_history(sid, [{"role": r, "content": c} for r, c in msgs])
    return sid


def _count(store, table, where="", args=()):
    conn = sqlite3.connect(store.db_path)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table} {where}", args).fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------
# plan():只看不删
# ---------------------------------------------------------------
def test_plan_is_read_only(store):
    """plan() 绝不许改数据 —— 它是"给人看的账单"。"""
    _mk_session(store, days_ago=400, msgs=[("user", "很老的消息")])
    before = (store._source_snapshot(), os.path.getsize(store.db_path))
    retention.plan(store, now=NOW)
    assert store._source_snapshot() == before[0]
    assert _count(store, "messages") == 1


def test_plan_picks_expired_sessions(store):
    old = _mk_session(store, days_ago=400, msgs=[("user", "超期的")])
    new = _mk_session(store, days_ago=10, msgs=[("user", "新的")])
    p = retention.plan(store, now=NOW)
    ids = [s["id"] for s in p["sessions"]]
    assert old in ids, "超过保留期的会话应被选中"
    assert new not in ids, "保留期内的会话不能动"


def test_plan_skips_active_session(store):
    """锁未过期 = 正在用,即便超期也不能归档。"""
    sid = _mk_session(store, days_ago=400, msgs=[("user", "超期但在用")])
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute("UPDATE sessions SET locked_by = 'pid:1:2', locked_at = ? WHERE id = ?",
                     (NOW.isoformat(), sid))
        conn.commit()
    finally:
        conn.close()
    p = retention.plan(store, now=NOW)
    assert sid not in [s["id"] for s in p["sessions"]], "活跃会话不能归档"


def test_plan_archives_stale_lock_holder(store):
    """锁已过期(进程退出没解锁)不算活跃 —— 可以归档。"""
    sid = _mk_session(store, days_ago=400, msgs=[("user", "超期且锁已失效")])
    stale = (NOW - timedelta(days=5)).isoformat()
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute("UPDATE sessions SET locked_by = 'pid:9:9', locked_at = ? WHERE id = ?",
                     (stale, sid))
        conn.commit()
    finally:
        conn.close()
    p = retention.plan(store, now=NOW)
    assert sid in [s["id"] for s in p["sessions"]]


def test_plan_respects_max_sessions(store, monkeypatch):
    """超过数量上限时,按最旧优先归档。"""
    monkeypatch.setattr(retention, "MAX_SESSIONS", 2)
    ids = [_mk_session(store, days_ago=d, msgs=[("user", f"第{d}天")])
           for d in (30, 20, 10)]
    p = retention.plan(store, now=NOW)
    chosen = [s["id"] for s in p["sessions"]]
    assert len(chosen) == 1, chosen
    assert chosen[0] == ids[0], "应归档最旧的那个"


# ---------------------------------------------------------------
# archive_sessions():整体搬走
# ---------------------------------------------------------------
def test_archive_moves_whole_session(store, tmp_path):
    """归档后主库不留残渣,归档库里能找回完整数据。"""
    sid = _mk_session(store, days_ago=400, msgs=[
        ("user", "问题一"), ("assistant", "答一"), ("user", "问题二")])
    out = str(tmp_path / "archive")

    path = retention.archive_sessions(store, [sid], out)

    assert path and os.path.exists(path)
    assert _count(store, "messages", "WHERE session_id = ?", (sid,)) == 0
    assert _count(store, "sessions", "WHERE id = ?", (sid,)) == 0
    # 归档库里有完整 3 条
    ac = sqlite3.connect(path)
    try:
        assert ac.execute("SELECT COUNT(*) FROM messages WHERE session_id = ?",
                          (sid,)).fetchone()[0] == 3
        assert ac.execute("SELECT COUNT(*) FROM sessions WHERE id = ?",
                          (sid,)).fetchone()[0] == 1
    finally:
        ac.close()


def test_archive_clears_fts_rows(store, tmp_path):
    """归档后 FTS 里不能留幽灵行 —— 否则搜索返回指向不存在消息的结果。"""
    sid = _mk_session(store, days_ago=400, msgs=[("user", "独特词彧鱻")])
    assert store.search("彧鱻"), "前置条件:归档前能搜到"

    retention.archive_sessions(store, [sid], str(tmp_path / "a"))

    for table in ("fts_en", "fts_zh"):
        assert _count(store, table, "WHERE session_id = ?", (sid,)) == 0, table
    assert not store.search("彧鱻"), "归档后不该再搜到"


def test_archive_keeps_other_sessions(store, tmp_path):
    """只动指定会话,别的会话一点不能少。"""
    old = _mk_session(store, days_ago=400, msgs=[("user", "老的")])
    keep = _mk_session(store, days_ago=5, msgs=[("user", "要留的")])
    retention.archive_sessions(store, [old], str(tmp_path / "a"))
    assert _count(store, "messages", "WHERE session_id = ?", (keep,)) == 1
    assert _count(store, "sessions", "WHERE id = ?", (keep,)) == 1


def test_archive_preserves_tool_pairing(store, tmp_path):
    """带 tool_calls 的会话整体搬走后,归档库里的配对仍完整。"""
    sid = store.create_session()
    created = (NOW - timedelta(days=400)).replace(microsecond=0).isoformat()
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute("UPDATE sessions SET created_at = ?, updated_at = ? WHERE id = ?",
                     (created, created, sid))
        conn.commit()
    finally:
        conn.close()
    store.save_history(sid, [
        {"role": "user", "content": "调个工具"},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "terminal", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "输出"},
    ])
    path = retention.archive_sessions(store, [sid], str(tmp_path / "a"))

    ac = sqlite3.connect(path)
    try:
        # tool_calls 存在 payload 里(JSON 原样),不在 content 列
        rows = ac.execute(
            "SELECT role, payload FROM messages WHERE session_id=? ORDER BY sequence",
            (sid,)).fetchall()
    finally:
        ac.close()
    assert len(rows) == 3, rows
    asst = [p for r, p in rows if r == "assistant"]
    assert asst and "c1" in asst[0], "tool_calls 必须跟着搬走(在 payload 里)"
    assert any(r == "tool" for r, _ in rows), "tool 回复也要在"


def test_archive_empty_list_is_noop(store, tmp_path):
    assert retention.archive_sessions(store, [], str(tmp_path / "a")) is None


# ---------------------------------------------------------------
# purge_archive():冷备份按时间清
# ---------------------------------------------------------------
def test_purge_removes_old_archive_rows(store):
    conn = sqlite3.connect(store.db_path)
    try:
        old = (NOW - timedelta(days=100)).isoformat()
        new = (NOW - timedelta(days=1)).isoformat()
        conn.execute("INSERT INTO tool_result_archive "
                     "(session_id, tool_call_id, folded_at, original_len, content) "
                     "VALUES ('s','c-old',?,10,'旧原文')", (old,))
        conn.execute("INSERT INTO tool_result_archive "
                     "(session_id, tool_call_id, folded_at, original_len, content) "
                     "VALUES ('s','c-new',?,10,'新原文')", (new,))
        conn.commit()
    finally:
        conn.close()

    n = retention.purge_archive(store, now=NOW)

    assert n == 1
    assert _count(store, "tool_result_archive") == 1
    assert _count(store, "tool_result_archive", "WHERE content = '新原文'") == 1


# ---------------------------------------------------------------
# run():dry-run 与 apply
# ---------------------------------------------------------------
def test_run_dry_run_changes_nothing(store, tmp_path):
    _mk_session(store, days_ago=400, msgs=[("user", "该归档的")])
    before = _count(store, "messages")
    r = retention.run(store, out_dir=str(tmp_path / "a"), apply=False, now=NOW)
    assert r["archived"] == 0 and r["archive_file"] is None
    assert _count(store, "messages") == before, "dry-run 不许改数据"


def test_run_apply_archives_and_marks_dirty(store, tmp_path):
    """apply 之后索引必须标脏 —— 数据的行数变了,快照不能还显示"已同步"。"""
    sid = _mk_session(store, days_ago=400, msgs=[("user", "该归档的")])
    store.ensure_search_index()

    r = retention.run(store, out_dir=str(tmp_path / "a"), apply=True, now=NOW)

    assert r["archived"] == 1
    assert r["archive_file"] and os.path.exists(r["archive_file"])
    assert _count(store, "messages", "WHERE session_id = ?", (sid,)) == 0
    conn = sqlite3.connect(store.db_path)
    try:
        dirty = conn.execute("SELECT v FROM meta WHERE k='fts_dirty'").fetchone()
    finally:
        conn.close()
    assert dirty and dirty[0] == "1", "归档后索引必须标脏"
