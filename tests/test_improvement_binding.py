from pathlib import Path
import pytest
from test_self_improve import _setup_multi_file_agent
import self_improve


@pytest.mark.parametrize("window", ["before", "proposal", "approval", "content", "second_content", "verification", "none"])
def test_improvement_binding_and_original_restore(tmp_path, monkeypatch, window):
    a, core, fa, fb = _setup_multi_file_agent(tmp_path, monkeypatch)
    a._ensure_session()
    a._input_source.busy.begin(a.current_session_id)
    sid, owner = a.current_session_id, a._session_owner
    calls = []
    def pause_cycle():
        a.session_store.set_control(sid, owner, "pause")
        a.session_store.set_control(sid, owner, "continue")
    def proposal(*args):
        calls.append("proposal")
        if window == "proposal":
            pause_cycle()
        return dict(root_cause="test", verification="test", changes=[
            dict(file="file_a.py", description="first"),
            dict(file="file_b.py", description="second")])
    def confirm(*args):
        calls.append("approval")
        if window == "approval":
            pause_cycle()
        return "y"
    def content(llm, path, description):
        calls.append(description)
        if window == "content" or (window == "second_content" and description == "second"):
            pause_cycle()
        return "new content\n"
    def verify(*args):
        calls.append("verify")
        if window == "verification":
            pause_cycle()
        return []
    monkeypatch.setattr(core, "generate_proposal", proposal)
    monkeypatch.setattr(a, "_make_confirm", lambda: confirm)
    monkeypatch.setattr(core, "_generate_new_content", content)
    monkeypatch.setattr(core, "verify_change", verify)
    if window == "before":
        a.session_store.set_control(sid, owner, "pause")
    result = a.run_improvement("terminal")
    assert result["status"] == ("ok" if window == "none" else "invalidated")
    assert fa.read_text() == ("new content\n" if window == "none" else "A0\n")
    assert fb.read_text() == ("new content\n" if window == "none" else "B0\n")
    retained = window in ("content", "second_content", "verification")
    assert bool(list(fa.parent.glob("*.improve-bak"))) == retained
    assert bool(a.session_store.runtime_snapshot(sid)["pending"]) == retained
    if window == "before":
        assert not calls
    if window == "proposal":
        assert calls == ["proposal"]
    assert not a.session_store.list_lessons()


def test_backup_restore_does_not_checkout_git(tmp_path, monkeypatch):
    target = tmp_path / "target.py"
    backup = tmp_path / "original.bak"
    target.write_text("generated")
    backup.write_text("uncommitted user work")
    monkeypatch.setattr(self_improve, "PROJECT_ROOT", str(tmp_path))
    def forbidden(*args, **kwargs):
        pytest.fail("git checkout must not overwrite the restored backup")
    monkeypatch.setattr(self_improve.subprocess, "run", forbidden)
    self_improve.rollback_file("target.py", str(backup))
    assert target.read_text() == "uncommitted user work"

@pytest.mark.parametrize("failure", ["verify", "binding", "rollback"])
def test_improvement_exception_recovery(tmp_path, monkeypatch, failure):
    a, core, fa, fb = _setup_multi_file_agent(tmp_path, monkeypatch)
    monkeypatch.setattr(core, "generate_proposal", lambda *args: dict(
        root_cause="test", verification="test", changes=[
            dict(file="file_a.py", description="first"),
            dict(file="file_b.py", description="second")]))
    monkeypatch.setattr(core, "_generate_new_content", lambda *args: "new\n")
    binding = a._bypass_binding_current
    def check(value):
        if failure == "binding" and fb.read_text() == "new\n":
            raise RuntimeError("snapshot unavailable")
        return binding(value)
    monkeypatch.setattr(a, "_bypass_binding_current", check)
    def verify(path):
        if path == "file_b.py" and failure != "binding":
            raise RuntimeError("verification crashed")
        return []
    monkeypatch.setattr(core, "verify_change", verify)
    rollback = core.rollback_file
    restored = []
    def restore(path, backup):
        restored.append(path)
        if failure == "rollback" and path == "file_b.py":
            raise OSError("restore denied")
        rollback(path, backup)
    monkeypatch.setattr(core, "rollback_file", restore)
    sentinel = fa.parent / "file_a.py.old.improve-bak"
    sentinel.write_text("older recovery data")
    result = a.run_improvement("terminal")
    assert result["status"] == ("recovery_failed" if failure == "rollback" else "apply_failed")
    assert fa.read_text() == "A0\n"
    assert restored == ["file_b.py", "file_a.py"]
    assert sentinel.read_text() == "older recovery data"
    remaining = [p for p in fa.parent.glob("*.improve-bak") if p != sentinel]
    if failure == "rollback":
        assert fb.read_text() == "new\n"
        assert len(remaining) == 2
        assert Path(result["backups"]["file_b.py"]).read_text() == "B0\n"
        assert a.session_store.runtime_snapshot(a.current_session_id)["pending"]
    else:
        assert fb.read_text() == "B0\n" and not remaining

@pytest.mark.parametrize("window", ["generation", "verification", "previous_file"])
def test_external_edit_is_not_overwritten(tmp_path, monkeypatch, window):
    a, core, fa, fb = _setup_multi_file_agent(tmp_path, monkeypatch)
    monkeypatch.setattr(core, "generate_proposal", lambda *args: dict(
        root_cause="test", verification="test", changes=[
            dict(file="file_a.py", description="first"),
            dict(file="file_b.py", description="second")]))
    def generate(llm, path, description):
        if window == "generation" and description == "first":
            fa.write_text("external edit")
        if window == "previous_file" and description == "second":
            fa.write_text("external edit")
            raise RuntimeError("generation failed")
        return "new\n"
    def verify(path):
        if window == "verification":
            fa.write_text("external edit")
        return []
    monkeypatch.setattr(core, "_generate_new_content", generate)
    monkeypatch.setattr(core, "verify_change", verify)
    result = a.run_improvement("terminal")
    assert fa.read_text() == "external edit"
    assert fb.read_text() == "B0\n"
    assert result["status"] == ("apply_failed" if window == "generation" else "recovery_failed")
    backups = list(fa.parent.glob("*.improve-bak"))
    if window == "generation":
        assert not backups
    else:
        assert len(backups) == (2 if window == "previous_file" else 1)
        assert Path(result["backups"]["file_a.py"]).read_text() == "A0\n"

@pytest.mark.parametrize("interrupt", ["crash", "settlement"])
def test_improvement_pending_survives_interrupted_completion(tmp_path, monkeypatch, interrupt):
    a, core, fa, fb = _setup_multi_file_agent(tmp_path, monkeypatch)
    monkeypatch.setattr(core, "generate_proposal", lambda *args: dict(root_cause="test", verification="test", changes=[dict(file="file_a.py", description="change")]))
    monkeypatch.setattr(core, "_generate_new_content", lambda *args: "new\n")
    save = a.session_store.save_history
    def fail_settle(*args, **kw):
        if kw.get("settled"):
            raise RuntimeError("settlement unavailable")
        return save(*args, **kw)
    def verify(*args):
        if interrupt == "crash":
            raise SystemExit("simulated process exit")
        return []
    monkeypatch.setattr(core, "verify_change", verify)
    if interrupt == "settlement":
        monkeypatch.setattr(a.session_store, "save_history", fail_settle)
        assert a.run_improvement("terminal")["status"] == "recovery_required"
    else:
        with pytest.raises(SystemExit):
            a.run_improvement("terminal")
    sid = a.current_session_id
    pending = a.session_store.runtime_snapshot(sid)["pending"]
    assert len(pending) == 1 and pending[0][1] == "self_improve"
    assert fa.read_text() == "new\n"
    history = a.session_store.load_history(sid)
    records = [(m.get("_meta") or {}) for m in history if (m.get("_meta") or {}).get("attempt") == pending[0][0]]
    assert records and Path(records[0]["backup"]).read_text() == "A0\n"
    a.session_store.release_session_lock(sid, a._session_owner)
    from test_runtime_recovery import agent
    b = agent(tmp_path, monkeypatch)
    b.session_store = a.session_store
    assert b.resume_session(sid)
    assert records[0]["backup"] in b.recovery_status()
    b.chat("continue")
    assert b.llm.main_calls == 0 and fa.read_text() == "new\n"
    b.control_session("resolve " + pending[0][0])
    assert b.llm.main_calls == 0 and fa.read_text() == "new\n"


def test_improvement_hard_exit_keeps_attempt_and_backup(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    project = tmp_path / "project"
    project.mkdir()
    target = project / "file.py"
    target.write_text("original")
    script = r'''
import os,sys
from pathlib import Path
root, base = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0,str(root/'tests'))
import core, self_improve, workspace
from conftest import ScriptedLLM
from session_store import SessionStore
from tools import create_default_registry
workspace.GARAGE_DIR=str(base/'garage')
core.PROJECT_ROOT=self_improve.PROJECT_ROOT=str(base/'project')
a=core.DummyAgent(ScriptedLLM([]),create_default_registry(),session_store=SessionStore(str(base/'crash.db')),log_dir=str(base/'logs'),system_prompt='test')
a.tools.get_tool_stats=lambda: {'terminal':{'calls':1,'errors':1}}
a._make_confirm=lambda: lambda prompt:'y'
core.generate_proposal=lambda *args: dict(root_cause='test',verification='test',changes=[dict(file='file.py',description='change')])
core._generate_new_content=lambda *args:'changed'
def exit_after_write(*args):
    (base/'sid.txt').write_text(a.current_session_id)
    os._exit(23)
core.verify_change=exit_after_write
a.run_improvement('terminal')
'''
    env = dict(os.environ, DUMMY_NO_INTERRUPT_LISTENER="1", PYTHONIOENCODING="utf-8")
    result = subprocess.run([sys.executable, "-c", script, str(Path(__file__).resolve().parents[1]), str(tmp_path)],
                            env=env, capture_output=True, timeout=30)
    assert result.returncode == 23, result.stderr.decode(errors="replace")
    from session_store import SessionStore
    store = SessionStore(str(tmp_path / "crash.db"))
    sid = (tmp_path / "sid.txt").read_text()
    pending = store.runtime_snapshot(sid)["pending"]
    assert len(pending) == 1 and pending[0][1] == "self_improve"
    record = next(m["_meta"] for m in store.load_history(sid) if (m.get("_meta") or {}).get("attempt") == pending[0][0])
    assert target.read_text() == "changed"
    assert Path(record["backup"]).read_text() == "original"
    assert store.acquire_session_lock(sid,"recovery-owner",force=True)[0]
    assert store.prepare_attempt(sid,"recovery-owner","self_improve","retry") is None
    assert store.acknowledge_attempt(sid,"recovery-owner",pending[0][0])
    assert target.read_text() == "changed"
