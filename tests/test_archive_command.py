"""
tests/test_archive_command.py — /archive 命令(2026-12-13)

============ 为什么需要这个文件 ============
retention.py(211 行)与 legacy_images.py(184 行)早就写完,都带
apply=False 的 dry-run 设计,但**没有任何生产调用入口** —— 写了不接
等于白写。SRS FR-3.3 一直挂着"CLI 接入待排期"。

本文件锁三件事:
1. dry-run 真的不改数据(不能"说预览却动库")
2. apply 真的归档(过期会话从主库消失、归档库生成)
3. 边界:没有待办项时给出明确提示,而不是空列表或报错
"""

import os
import sqlite3
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import main as M  # noqa: E402
import retention  # noqa: E402
from session_store import SessionStore  # noqa: E402


@pytest.fixture
def store(tmp_path):
    """独立的临时库 —— 绝不碰真实的 session.db。"""
    return SessionStore(db_path=str(tmp_path / "session.db"))


def _add_session(store, sid: str, days_ago: int, n_msgs: int = 0):
    """造一个 N 天前的会话。"""
    ts = (datetime.utcnow() - timedelta(days=days_ago)).isoformat()
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (id, created_at, updated_at) VALUES (?,?,?)",
            (sid, ts, ts))
        for i in range(n_msgs):
            conn.execute(
                "INSERT INTO messages (session_id, sequence, role, content, payload,"
                " created_at) VALUES (?,?,?,?,?,?)",
                (sid, i, "user", f"msg {i}", "{}", ts))
        conn.commit()
    finally:
        conn.close()


def _count_sessions(store) -> int:
    conn = sqlite3.connect(store.db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    finally:
        conn.close()


class TestDryRun:
    """/archive 不带 apply → 只出计划,一个字节都不改。"""

    def test_expired_session_listed(self, store):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        lines = M.handle_archive_command("/archive", store)
        text = "\n".join(lines)
        assert "old-0001" in text
        assert "待归档会话 1 个" in text

    def test_dry_run_does_not_touch_data(self, store):
        """**核心断言**:预览完数据库会话数不变。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        before = _count_sessions(store)
        M.handle_archive_command("/archive", store)
        assert _count_sessions(store) == before, "dry-run 改了数据"

    def test_says_it_is_preview(self, store):
        """必须明确告诉用户"什么都没改" —— 否则会以为已经执行了。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        text = "\n".join(M.handle_archive_command("/archive", store))
        assert "什么都没改" in text
        assert "/archive apply" in text

    def test_nothing_to_do_message(self, store):
        """没有待办项时给明确提示,不是空列表。"""
        lines = M.handle_archive_command("/archive", store)
        assert len(lines) >= 1
        assert "没有需要归档" in "\n".join(lines)


class TestApply:
    """/archive apply → 真的执行。"""

    def test_apply_removes_expired_session(self, store):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        assert _count_sessions(store) == 1

        lines = M.handle_archive_command("/archive apply", store, apply=True)
        assert _count_sessions(store) == 0, "过期会话没有被归档"
        assert any("已归档 1 个会话" in l for l in lines)

    def test_apply_creates_archive_db(self, store, tmp_path):
        """归档成独立库,不是直接删 —— 还能回查。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        M.handle_archive_command("/archive apply", store, apply=True)
        archives = list(tmp_path.glob("**/history_*.db"))
        assert archives, "没有生成归档库"

    def test_recent_session_kept(self, store):
        """**不能误删**:只归档过期会话,近期的必须留着。"""
        _add_session(store, "recent-01", days_ago=1)
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)

        M.handle_archive_command("/archive apply", store, apply=True)
        conn = sqlite3.connect(store.db_path)
        try:
            left = [r[0] for r in conn.execute("SELECT id FROM sessions")]
        finally:
            conn.close()
        assert "recent-01" in left, "近期会话被误归档"
        assert "old-0001" not in left

    def test_apply_after_apply_is_noop(self, store):
        """幂等:执行完再执行一次,应为空计划。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        M.handle_archive_command("/archive apply", store, apply=True)
        text = "\n".join(M.handle_archive_command("/archive apply", store, apply=True))
        assert "没有需要归档" in text


class TestCommandParsing:
    """命令解析:apply 由参数或调用方决定。"""

    def test_apply_flag_via_argument(self, store):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        assert _count_sessions(store) == 1
        M.handle_archive_command("/archive", store, apply=True)
        assert _count_sessions(store) == 0

    def test_apply_keyword_in_text(self, store):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        M.handle_archive_command("/archive apply", store)
        assert _count_sessions(store) == 0

    def test_case_insensitive(self, store):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        M.handle_archive_command("/ARCHIVE APPLY", store)
        assert _count_sessions(store) == 0


class TestRobustness:
    """出错不能让 REPL 崩。"""

    def test_plan_failure_returns_message(self, store, monkeypatch):
        monkeypatch.setattr(retention, "plan",
                            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
        lines = M.handle_archive_command("/archive", store)
        assert any("无法生成归档计划" in l for l in lines), lines

    def test_run_failure_returns_message(self, store, monkeypatch):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        monkeypatch.setattr(retention, "run",
                            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
        lines = M.handle_archive_command("/archive apply", store, apply=True)
        assert any("归档执行失败" in l for l in lines), lines
