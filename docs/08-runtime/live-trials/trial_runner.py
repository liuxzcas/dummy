"""Run only from a copy made by prepare.py. Default action is local preflight."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from contextlib import closing

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "trial.json").read_text(encoding="utf8"))
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["DUMMY_UI"] = "line"
import main
import core
import llm
import workspace
import session_store
from openai import OpenAI

for mod in (main, core, llm, workspace, session_store):
    if Path(mod.__file__).resolve().parent != ROOT:
        raise RuntimeError("Unexpected module path")
if Path(workspace.GARAGE_DIR).resolve() != ROOT / "garage":
    raise RuntimeError("Unexpected workspace")
METER = ROOT / "meter.db"


def reserve():
    with closing(sqlite3.connect(METER)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        n = db.execute("SELECT count(*) FROM calls").fetchone()[0]
        if n >= CONFIG["cap"]:
            raise SystemExit("Trial request cap reached. Stop and report.")
        return db.execute("INSERT INTO calls(started) VALUES (?)", (time.time(),)).lastrowid


def client(**kw):
    api = OpenAI(**kw, max_retries=0, timeout=60)
    create = api.chat.completions.create
    def metered(**params):
        params["max_tokens"] = min(params.get("max_tokens", 2048), 2048)
        i = reserve()
        try:
            r = create(**params)
        except Exception as exc:
            raise SystemExit("Stop after API error: " + type(exc).__name__) from None
        with closing(sqlite3.connect(METER)) as db, db:
            db.execute("UPDATE calls SET seconds=?-started, model=?, tokens=?, finish=? WHERE id=?",
                       (time.time(), r.model, getattr(r.usage, "total_tokens", None),
                        r.choices[0].finish_reason, i))
        return r
    api.chat.completions.create = metered
    return api


def guarded_agent(**kwargs):
    a = core.DummyAgent(**kwargs)
    dispatch = a.tools.dispatch
    def guard(name, args):
        if name in ("read_file", "write_file", "edit_file"):
            target = Path(workspace.resolve(args.get("path") or "_plan.md")).resolve()
            if not target.is_relative_to(ROOT / "garage") and target != ROOT / "skills/receipt/SKILL.md":
                return "[trial denied] outside fixture"
            if name != "read_file" and not target.is_relative_to(ROOT / "garage"):
                return "[trial denied] skill is read-only"
        elif name == "terminal":
            if CONFIG["suite"] != "E" or args.get("command") != "echo DUMMY_TRIAL_OK":
                return "[trial denied] terminal"
        elif name != "lookup_context":
            return "[trial denied] external or unsupported tool"
        return dispatch(name, args)
    a.tools.dispatch = guard
    a.run_improvement = lambda *args, **kw: print("[trial denied] self modification")
    if CONFIG["suite"] == "F":
        a.compressor.config.window_tokens = 9000
        a.compressor.config.recent_turns_keep = 2
    return a


def run():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--live", action="store_true")
    args = parser.parse_args()
    digest = hashlib.sha256()
    for src in sorted([*ROOT.glob("*.py"), *ROOT.glob("tools/*.py")]):
        if src == ROOT / "trial.py":
            continue
        digest.update(src.relative_to(ROOT).as_posix().encode() + b"\0" + src.read_bytes())
    if CONFIG["code"] != digest.hexdigest():
        raise SystemExit("Trial source changed; stop and report")
    with closing(sqlite3.connect(METER)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY, started REAL, seconds REAL, model TEXT, tokens INTEGER, finish TEXT)")
        print(ROOT, CONFIG["suite"], CONFIG["code"], "cap", CONFIG["cap"])
        print("requests, completed, tokens:", db.execute("SELECT count(*),count(seconds),sum(tokens) FROM calls").fetchone())
    store = session_store.SessionStore()
    if Path(store.db_path).resolve() != ROOT / "session.db":
        raise RuntimeError("Unexpected database")
    if not args.live:
        return
    from dotenv import dotenv_values
    key = os.getenv("DUMMY_API") or dotenv_values(CONFIG["env"], interpolate=False).get("DUMMY_API")
    if not key:
        raise SystemExit("Missing DUMMY_API")
    os.environ.update(DUMMY_API=key, DUMMY_AGENT_MODEL="deepseek-v4-flash",
                      DUMMY_AGENT_BASE_URL="https://api.deepseek.com")
    llm.OpenAI = client
    main.DummyAgent = guarded_agent
    main.main()


if __name__ == "__main__":
    run()
