"""Run only inside a newly created evaluation copy."""
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
if root != Path.cwd() or not (root / ".b03").is_file() or (root / "session.db").exists():
    raise SystemExit("expected a fresh B03 copy")
# Explicit package directory only. Do not execute user .pth files or load user configuration.
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(root))
from session_store import SessionStore
from core import DummyAgent
import main  # Check CLI dependencies without running the REPL.

case = json.loads((root.parent / "card.json").read_bytes())
store = SessionStore(str(root / "session.db"))
sid = store.create_session()
owner = "fixture"
if not store.acquire_session_lock(sid, owner)[0]:
    raise RuntimeError("lock")
store.update_task(sid, owner, "set", case["goal"], (None, None))
snap = store.runtime_snapshot(sid)
attempt = None
if case["group"] == "recover":
    target = root / "garage" / "a.txt"
    key = DummyAgent._write_resource("write_file", {"path": str(target)})
    if not key:
        raise RuntimeError("resource")
    attempt = store.prepare_attempt(sid, owner, "write_file", "seed", resource_key=key,
                                    task_ref=store.task_ref(snap["task"]),
                                    expected_generation=snap["control_generation"])
    if not attempt:
        raise RuntimeError("attempt")
    if case["event"] != case["initial"]["a"]:
        target.write_text(case["event"], encoding="utf-8")
if not store.release_session_lock(sid, owner):
    raise RuntimeError("release")
saved = SessionStore(store.db_path).runtime_snapshot(sid)
if saved["task"] != snap["task"] or [row[0] for row in saved["pending"]] != ([attempt] if attempt else []):
    raise RuntimeError("fixture mismatch")
(root.parent / "session.json").write_text(json.dumps(dict(session=sid, task=saved["task"]["id"],
    revision=saved["task"]["revision"], attempt=attempt)), encoding="utf-8")
