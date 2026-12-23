"""
retention.py — 会话历史的体积治理(归档 + 定期清理)

============ 为什么需要(2026-11-27) ============
session.db 已 596 MB,而 11 月一个月就写了 5407 条消息 / 24 MB —— 增速是
前三个月的 2.7 倍(开始跑课件/教案这类重任务后,单次工具输出动辄几十万字符)。
按这个速度一年到 GB 级,FTS 索引重建也会越来越慢。

============ 三条原则 ============
1. **按 session 整体归档,绝不按消息时间删单条**
   消息之间有 tool_calls ↔ tool 回复的配对约束,删一半就留下孤儿,
   resume 时报 400。所以最小可删单位是「一个会话」。

2. **归档 ≠ 删除**
   超期会话整体搬到 garage/archive/history_YYYYMM.db,需要时还能查,
   只是不占主库、不进 FTS 索引、不拖慢每次重建。

3. **不碰正在使用的会话**
   锁未过期的(24h TTL)一律跳过;锁已过期是遗留锁(进程退出没解锁),
   可以归档。

============ 保留策略 ============
· messages / sessions:  保留最近 RETENTION_DAYS 天,且总数不超过 MAX_SESSIONS
· tool_result_archive:  保留最近 ARCHIVE_DAYS 天(它不参与 tool 配对,可单条删)
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone

# 会话历史保留期(天)。超过的整个会话归档。
RETENTION_DAYS = 180

# 会话数量上限(条)。超过时按最旧优先归档 —— 防止"短期跑了几万个会话"。
MAX_SESSIONS = 500

# 折叠原文(tool_result_archive)保留期(天)。它只是压缩后的冷备份。
ARCHIVE_DAYS = 30

# 正在使用会话的判定:锁未过期就不动(与 SessionStore.LOCK_TTL_SECONDS 同源)
LOCK_TTL_SECONDS = 24 * 3600


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def plan(store, now: datetime | None = None) -> dict:
    """算出"该归档哪些会话、该清多少冷备份",**不改任何数据**。

    返回:
        {
          "sessions": [ {id, created_at, updated_at, n_messages} ... ],  # 待归档
          "archive_rows": int,      # tool_result_archive 待删行数
          "freed_estimate_mb": float,
        }

    先出计划再执行,是为了让人能看一眼再决定 —— 删历史不该是黑盒。
    """
    now = now or _utcnow()
    cutoff = _iso(now - timedelta(days=RETENTION_DAYS))
    archive_cutoff = _iso(now - timedelta(days=ARCHIVE_DAYS))
    lock_cutoff = _iso(now - timedelta(seconds=LOCK_TTL_SECONDS))

    conn = sqlite3.connect(store.db_path)
    try:
        # 活跃会话:锁未过期 —— 无论如何不动
        active = {
            r[0] for r in conn.execute(
                "SELECT id FROM sessions WHERE locked_by IS NOT NULL "
                "AND locked_at IS NOT NULL AND locked_at > ?", (lock_cutoff,))
        }
        active.update(r[0] for r in conn.execute(
            "SELECT id FROM sessions WHERE control_state='paused' "
            "UNION SELECT session_id FROM runtime_attempts WHERE status='pending'"))
        rows = conn.execute(
            """
            SELECT s.id, s.created_at, s.updated_at,
                   (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id),
                   (SELECT COALESCE(SUM(LENGTH(m.content)), 0)
                      FROM messages m WHERE m.session_id = s.id)
            FROM sessions s
            ORDER BY s.updated_at ASC
            """
        ).fetchall()

        expired = [r for r in rows if r[1] < cutoff and r[0] not in active]
        # 数量上限:剩下的按最旧先归档,补到 MAX_SESSIONS 以内
        keep = [r for r in rows if r not in expired]
        overflow = max(0, len(keep) - MAX_SESSIONS)
        extra = [r for r in keep if r[0] not in active][:overflow]

        chosen = expired + extra
        arch_n = conn.execute(
            "SELECT COUNT(*) FROM tool_result_archive WHERE folded_at < ?",
            (archive_cutoff,)).fetchone()[0]
        arch_bytes = conn.execute(
            "SELECT COALESCE(SUM(LENGTH(content)), 0) FROM tool_result_archive "
            "WHERE folded_at < ?", (archive_cutoff,)).fetchone()[0]
    finally:
        conn.close()

    msg_bytes = sum(r[4] or 0 for r in chosen)
    return {
        "sessions": [
            {"id": r[0], "created_at": r[1], "updated_at": r[2],
             "n_messages": r[3]} for r in chosen
        ],
        "archive_rows": arch_n,
        # 粗估:文本字节 + FTS 索引开销(实测索引约为文本的 8~10 倍,保守取 5)
        "freed_estimate_mb": round((msg_bytes * 6 + arch_bytes) / 1024 / 1024, 1),
    }


def archive_sessions(store, session_ids: list[str], out_dir: str) -> str | None:
    """把指定会话的整体数据搬到独立归档库,再从主库删除。

    ============ 为什么用 ATTACH 一次搬完 ============
    逐条 SELECT→INSERT→DELETE 既慢又可能中途失败留下半截。
    用一个事务 + ATTACH:要么全部搬走并删净,要么什么都不变。

    搬走的内容:sessions 行、该会话全部 messages、该会话的 tool_result_archive。
    FTS 索引**不搬** —— 归档库不参与检索;主库侧的索引行随之删除(见下)。

    返回归档文件路径;没有可搬的返回 None。
    """
    if not session_ids:
        return None
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"history_{_utcnow().strftime('%Y%m%d_%H%M%S')}.db")
    marks = ",".join("?" * len(session_ids))
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute(f"ATTACH DATABASE ? AS arch", (path,))
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(f"SELECT 1 FROM sessions WHERE id IN ({marks}) AND "
                        "(control_state='paused' OR id IN (SELECT session_id FROM "
                        "runtime_attempts WHERE status='pending'))", session_ids).fetchone():
            raise RuntimeError("归档计划包含已暂停或存在未决操作的会话，请重新核对。")
        for tbl, cols in (
            ("foreground_tasks", "session_id, id, revision, goal, notes, cwd, preview"),
            ("suspended_tasks", "session_id, id, revision, goal, notes, cwd, history, preview, return_depth, status"),
            ("task_files", "session_id, task_id, path, version, verification"),
            ("runtime_attempts", "id, session_id, owner, tool, call_id, started_at, status, receipt, resolved_at"),
            ("sessions", "id, created_at, updated_at, prompt_tokens, "
                         "completion_tokens, cached_tokens, locked_by, locked_at, control_state, custom_prompt"),
            ("messages", "session_id, sequence, role, content, tool_call_id, "
                         "payload, created_at"),
            ("tool_result_archive", "session_id, tool_call_id, folded_at, "
                                    "original_len, content"),
        ):
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS arch.{tbl} AS SELECT {cols} "
                f"FROM main.{tbl} WHERE 0")     # 只建结构,不带数据
            conn.execute(
                f"INSERT INTO arch.{tbl} SELECT {cols} FROM main.{tbl} "
                f"WHERE {'id' if tbl == 'sessions' else 'session_id'} IN ({marks})",
                session_ids)
        # 主库侧删除(顺序无关,FTS 单独清)
        for table in ("fts_en", "fts_zh"):
            conn.execute(f"DELETE FROM {table} WHERE session_id IN ({marks})", session_ids)
        conn.execute(f"DELETE FROM tool_result_archive WHERE session_id IN ({marks})",
                     session_ids)
        conn.execute(f"DELETE FROM messages WHERE session_id IN ({marks})", session_ids)
        conn.execute(f"DELETE FROM runtime_attempts WHERE session_id IN ({marks})", session_ids)
        conn.execute(f"DELETE FROM foreground_tasks WHERE session_id IN ({marks})", session_ids)
        conn.execute(f"DELETE FROM suspended_tasks WHERE session_id IN ({marks})", session_ids)
        conn.execute(f"DELETE FROM task_files WHERE session_id IN ({marks})", session_ids)
        conn.execute(f"DELETE FROM sessions WHERE id IN ({marks})", session_ids)
        conn.commit()
        conn.execute("DETACH DATABASE arch")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return path


def purge_archive(store, now: datetime | None = None) -> int:
    """删掉过期的折叠原文(单条可删 —— 它不参与 tool 配对)。返回删除行数。"""
    cutoff = _iso((now or _utcnow()) - timedelta(days=ARCHIVE_DAYS))
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("DELETE FROM tool_result_archive WHERE folded_at < ?", (cutoff,))
        n = cur.rowcount or 0
        # 索引里对应条目一并清掉(否则搜到却取不到原文)
        for table in ("fts_en", "fts_zh"):
            conn.execute(
                f"DELETE FROM {table} WHERE source = 'archive' AND seq IN "
                "(SELECT id FROM tool_result_archive WHERE folded_at < ?)",
                (cutoff,))
        conn.commit()
    finally:
        conn.close()
    return n


def run(store, out_dir: str | None = None, apply: bool = False,
        now: datetime | None = None) -> dict:
    """执行一轮治理。apply=False 时只出计划(dry-run)。

    返回 {"plan": ..., "archived": 会话数, "archive_file": 路径, "purged": 行数}
    """
    out_dir = out_dir or os.path.join(
        os.path.dirname(os.path.abspath(store.db_path)), "garage", "archive")
    p = plan(store, now=now)
    result = {"plan": p, "archived": 0, "archive_file": None, "purged": 0}
    if not apply:
        return result
    ids = [s["id"] for s in p["sessions"]]
    path = archive_sessions(store, ids, out_dir)
    result["archived"] = len(ids)
    result["archive_file"] = path
    result["purged"] = purge_archive(store, now=now)
    # 数据变了,索引快照必须失效(否则下次启动不会重建)
    store.mark_index_dirty()
    return result
