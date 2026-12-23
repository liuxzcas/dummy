"""V11 old producer -> current migration; not an execution rollback approval."""
import importlib.util
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from session_store import SessionStore

BASE = "42a78d43f15055db77d80c94aac3efca0d8001b5"


@pytest.mark.parametrize("pending", [False, True])
def test_old_producer_upgrade_preserves_assets(tmp_path, pending):
    root = Path(__file__).resolve().parents[1]
    source = subprocess.check_output(["git", "show", f"{BASE}:session_store.py"], cwd=root)
    module_path = tmp_path / "legacy_store.py"
    module_path.write_bytes(source)
    name = "sdd_v11_legacy_store"
    spec = importlib.util.spec_from_file_location(name, module_path)
    legacy = importlib.util.module_from_spec(spec)
    sys.modules[name] = legacy
    try:
        spec.loader.exec_module(legacy)
        path = tmp_path / "old.db"
        old = legacy.SessionStore(str(path))
        sid = old.create_session()
        assert old.acquire_session_lock(sid, "old-owner")[0]
        history = [dict(role="user", content="original dialogue"),
                   dict(role="assistant", content="original answer")]
        old.save_history(sid, history, owner="old-owner")
        mid = old.add_memory(sid, "original fact")
        vid = old.current_version_id(mid)
        event = old.add_event(sid, "original evidence")
        old.add_evidence(mid, event, snippet="original evidence", version_id=vid)
        token = old.prepare_attempt(sid, "old-owner", "write_file", "old-call")
        if not pending:
            old.save_history(sid, history, owner="old-owner", settled=[token])
        else:
            old.set_control(sid, "old-owner", "pause")
        before_mem = old.list_memories()
        before_ev = old.list_evidence(mid)
        with sqlite3.connect(path) as conn:
            assert "control_generation" not in {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
            with sqlite3.connect(tmp_path / "pre-upgrade.db") as backup:
                conn.backup(backup)
        current = SessionStore(str(path))
        snap = current.runtime_snapshot(sid)
        assert snap["control_generation"] == 0
        assert snap["state"] == ("paused" if pending else "ready")
        assert snap["owner"] == "old-owner" and bool(snap["pending"]) == pending
        assert current.load_history(sid) == history
        assert current.list_memories() == before_mem
        assert current.list_evidence(mid) == before_ev
        assert current.current_version_id(mid) == vid
        assert SessionStore(str(path)).runtime_snapshot(sid) == snap
        current.set_control(sid, "old-owner", "pause")
        current.set_control(sid, "old-owner", "continue")
        assert current.runtime_snapshot(sid)["control_generation"] > snap["control_generation"]
        assert current.prepare_attempt(
            sid, "old-owner", "read_file", "stale-call", expected_generation=0) is None
        assert bool(current.runtime_snapshot(sid)["pending"]) == pending
        if pending:
            assert current.runtime_snapshot(sid)["pending"][0][0] == token
        assert current.load_history(sid) == history
        assert current.list_evidence(mid) == before_ev
    finally:
        sys.modules.pop(name, None)
