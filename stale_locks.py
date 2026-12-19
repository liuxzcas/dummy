"""
stale_locks.py — 清理"持有进程已不存在"的遗留会话锁

============ 为什么需要(2026-12-01 用户实际遇到) ============
用户:`dummy` 恢复会话时报:
    ⚠️ 会话被其他进程持有, autopilot 下不接管:
      被 pid:27312:1796119396 持有(自 2026-12-01T10:03:21+00:00)

但那个进程早就退出了 —— 关窗口/崩溃/强杀时 release_session_lock() 没执行,
锁留在库里。而 LOCK_TTL_SECONDS = 24 小时,要等一天才会自动失效。
结果:24 小时内那个会话根本恢复不了。

============ 判定依据:pid + 进程启动时间,两者都要对 ============
锁的持有者编码是 "pid:<pid>:<启动时间戳>"(见 core._session_owner)。
只查 pid 是否存在不够 —— pid 会被系统复用,一个完全无关的新进程
可能正好占了同一个号。所以再比对一次进程创建时间。

拿不到创建时间时(平台不支持/wmic 被移除)退化为"只看 pid 是否存活":
宁可判成"还活着"而让用户多等,也不误清别人的锁。

============ 只在这个时机跑 ============
启动时清理一次(见 core 的 init 流程),不在对话路径上 ——
它要调系统命令,几百毫秒的事没必要每轮做。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

# 残留锁超过这个时长没有心跳,即使 pid 还活着也不再信任(防 pid 复用误判)
_GRACE_SECONDS = 60


def _parse_owner(owner: str) -> tuple[int, int] | None:
    """"pid:27312:1796119396" → (27312, 1796119396);格式不符返回 None。"""
    m = re.fullmatch(r"pid:(\d+):(\d+)(?::[0-9a-f]{32})?", (owner or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def _process_creation_epoch(pid: int) -> float | None:
    """查进程创建时间(epoch 秒);查不到返回 None。"""
    if sys.platform == "win32":
        try:
            r = subprocess.run(
                ["wmic", "process", "where", f"ProcessId={pid}",
                 "get", "CreationDate", "/format:list"],
                capture_output=True, text=True, timeout=5, errors="ignore")
            m = re.search(r"CreationDate=(\d{14})", r.stdout or "")
            if not m:
                return None
            from datetime import datetime
            return datetime.strptime(m.group(1), "%Y%m%d%H%M%S").timestamp()
        except Exception:
            return None
    try:                                   # POSIX:/proc/<pid> 的目录时间
        return os.stat(f"/proc/{pid}").st_ctime
    except Exception:
        return None


def is_alive(owner: str) -> bool:
    """锁的持有进程是否还在运行。

    判据(任一不满足就算"已死"):
      · pid 存在
      · 进程创建时间与锁里记录的一致(±60 秒容差,防 pid 复用)
    拿不到创建时间时只按 pid 判 —— 保守,不误清。
    """
    parsed = _parse_owner(owner)
    if not parsed:
        return False                       # 格式不认识 → 视为残留,可清
    pid, stamp = parsed
    created = _process_creation_epoch(pid)
    if created is None:
        # 拿不到创建时间:pid 查不到 → 死;查得到 → 保守认为活着
        return _pid_exists(pid)
    return abs(created - stamp) <= _GRACE_SECONDS


def _pid_exists(pid: int) -> bool:
    if sys.platform == "win32":
        try:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                               capture_output=True, text=True, timeout=5, errors="ignore")
            return str(pid) in (r.stdout or "")
        except Exception:
            return True                    # 查不了就保守当活
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def clean_stale_locks(store, verbose: bool = False) -> list[dict]:
    """清掉持有进程已不存在的锁。返回被清掉的列表(便于汇报/测试)。

    只动 locked_by 非空的会话;活着的锁一个都不碰。
    """
    import sqlite3

    conn = sqlite3.connect(store.db_path)
    try:
        rows = conn.execute(
            "SELECT id, locked_by, locked_at FROM sessions WHERE locked_by IS NOT NULL"
        ).fetchall()
    finally:
        conn.close()

    cleared = []
    for sid, owner, locked_at in rows:
        if is_alive(owner):
            continue
        conn = sqlite3.connect(store.db_path)
        try:
            conn.execute("PRAGMA busy_timeout = 10000")
            # 带 locked_by 条件:期间若被别人重新抢到锁,就不清
            conn.execute(
                "UPDATE sessions SET locked_by = NULL, locked_at = NULL "
                "WHERE id = ? AND locked_by = ?", (sid, owner))
            conn.commit()
            cleared.append({"session_id": sid, "owner": owner, "locked_at": locked_at})
        finally:
            conn.close()

    if verbose and cleared:
        from ui import ui
        ui.raw(f"  🧹 已清理 {len(cleared)} 个遗留会话锁(持有进程已退出)")
    return cleared
