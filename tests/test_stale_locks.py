"""
tests/test_stale_locks.py — 清理"持有进程已不存在"的遗留会话锁

============ 用户实际遇到(2026-12-01) ============
恢复会话时报:
    ⚠️ 会话被其他进程持有, autopilot 下不接管:
      被 pid:27312:1796119396 持有(自 2026-12-01T10:03:21+00:00)
但那个进程早就退出了 —— 关窗口/崩溃/强杀时 release_session_lock()
执行不到,锁留在库里。而 LOCK_TTL_SECONDS = 24 小时,要等一天才自动失效。
结果:那个会话一整天都恢复不了。

============ 本文件锁的边界 ============
1. **活着的锁一个都不能清** —— 清错了会导致两个进程同时写同一个会话
2. pid 存在但启动时间对不上(pid 复用)→ 判为残留
3. 格式不认识的 owner → 视为残留
4. 查不到进程信息时保守处理(当活着,不清)
5. 清理时带 locked_by 条件,防止清掉期间被别人重新抢到的锁
"""

import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import stale_locks  # noqa: E402
from session_store import SessionStore  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini


@pytest.fixture()
def store(tmp_path):
    return SessionStore(db_path=str(tmp_path / "t.db"))


def _lock(store, sid, owner, when="2026-12-01T10:00:00+00:00"):
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute("UPDATE sessions SET locked_by=?, locked_at=? WHERE id=?",
                     (owner, when, sid))
        conn.commit()
    finally:
        conn.close()


def _lock_of(store, sid):
    conn = sqlite3.connect(store.db_path)
    try:
        return conn.execute("SELECT locked_by, locked_at FROM sessions WHERE id=?",
                            (sid,)).fetchone()
    finally:
        conn.close()


# ---------------------------------------------------------------
# owner 解析
# ---------------------------------------------------------------
def test_parse_owner():
    assert stale_locks._parse_owner("pid:27312:1796119396") == (27312, 1796119396)


@pytest.mark.parametrize("bad", ["", "pid:", "pid:abc:123", "27312", "pid:1:2:3", None])
def test_parse_owner_rejects_garbage(bad):
    assert stale_locks._parse_owner(bad) is None


def test_garbage_owner_counts_as_stale(store):
    """格式不认识 → 视为残留,可清(没人能证明它属于活进程)。"""
    sid = store.create_session()
    _lock(store, sid, "something-weird")
    assert stale_locks.is_alive("something-weird") is False
    cleared = stale_locks.clean_stale_locks(store)
    assert len(cleared) == 1
    assert _lock_of(store, sid)[0] is None


# ---------------------------------------------------------------
# 死进程的锁要清
# ---------------------------------------------------------------
def test_dead_pid_lock_cleared(store, monkeypatch):
    """持有进程不存在 → 清掉。这是用户遇到的那个场景。"""
    sid = store.create_session()
    _lock(store, sid, "pid:999999:1700000000")
    monkeypatch.setattr(stale_locks, "is_alive", lambda o: False)

    cleared = stale_locks.clean_stale_locks(store)

    assert len(cleared) == 1
    assert cleared[0]["session_id"] == sid
    assert _lock_of(store, sid)[0] is None


# ---------------------------------------------------------------
# 活着的锁绝不动
# ---------------------------------------------------------------
def test_live_lock_untouched(store, monkeypatch):
    """**核心断言**:持有进程还在 → 一个字节都不改。

    清错了的后果是两个进程同时写同一会话,数据可能互相覆盖。
    """
    sid = store.create_session()
    _lock(store, sid, "pid:12345:1700000000")
    monkeypatch.setattr(stale_locks, "is_alive", lambda o: True)

    cleared = stale_locks.clean_stale_locks(store)

    assert cleared == []
    assert _lock_of(store, sid)[0] == "pid:12345:1700000000"


def test_mixed_locks(store, monkeypatch):
    """一批会话里只有死的那几个被清。"""
    dead1 = store.create_session()
    live = store.create_session()
    dead2 = store.create_session()
    _lock(store, dead1, "pid:111:100")
    _lock(store, live, "pid:222:200")
    _lock(store, dead2, "pid:333:300")

    monkeypatch.setattr(stale_locks, "is_alive", lambda o: o == "pid:222:200")
    cleared = stale_locks.clean_stale_locks(store)

    assert {c["session_id"] for c in cleared} == {dead1, dead2}
    assert _lock_of(store, live)[0] == "pid:222:200"


def test_unlocked_sessions_ignored(store, monkeypatch):
    """没上锁的会话不该出现在结果里。"""
    store.create_session()
    monkeypatch.setattr(stale_locks, "is_alive", lambda o: False)
    assert stale_locks.clean_stale_locks(store) == []


# ---------------------------------------------------------------
# 竞态:清理时锁已被别人抢走
# ---------------------------------------------------------------
def test_lock_taken_meanwhile_not_cleared(store, monkeypatch):
    """扫描时是死锁,清理前被别人重新抢到 —— 带条件更新,不会误清。"""
    sid = store.create_session()
    _lock(store, sid, "pid:111:100")

    real_is_alive = stale_locks.is_alive

    def race(owner):
        # 第一次判定后,把锁换成另一个 holder(模拟别人抢到)
        _lock(store, sid, "pid:222:200")
        return False

    monkeypatch.setattr(stale_locks, "is_alive", race)
    stale_locks.clean_stale_locks(store)

    assert _lock_of(store, sid)[0] == "pid:222:200", "别人新抢的锁不能被清掉"


# ---------------------------------------------------------------
# 真实进程判定(不 mock,验证 is_alive 本身)
# ---------------------------------------------------------------
def test_alive_detects_current_process():
    """当前进程的锁必须判为活着。"""
    pid = os.getpid()
    created = stale_locks._process_creation_epoch(pid)
    if created is None:
        pytest.skip("本平台拿不到进程创建时间")
    assert stale_locks.is_alive(f"pid:{pid}:{int(created)}") is True


def test_alive_rejects_wrong_timestamp():
    """pid 相同但启动时间对不上 → pid 复用,判为残留。"""
    pid = os.getpid()
    created = stale_locks._process_creation_epoch(pid)
    if created is None:
        pytest.skip("本平台拿不到进程创建时间")
    assert stale_locks.is_alive(f"pid:{pid}:{int(created) - 100000}") is False
