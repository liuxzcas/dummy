"""Business acceptance through main.main, offline and limited to temporary files."""
import re
import sys
from pathlib import Path

import pytest

import core
import main
import workspace
from conftest import ScriptedLLM, pairing_ok
from session_store import SessionStore

pytestmark = pytest.mark.core


@pytest.fixture(params=[False, True], ids=["manual", "auto"])
def cli(request, monkeypatch, tmp_path):
    monkeypatch.setenv("DUMMY_NO_INTERRUPT_LISTENER", "1")
    monkeypatch.setenv("DUMMY_API", "offline")
    monkeypatch.setenv("DUMMY_AGENT_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("DUMMY_AGENT_MODEL", "fixture")
    monkeypatch.setattr(sys, "argv", ["main.py"] + (["--autopilot"] if request.param else []))
    output, prompts, calls, inputs, turns = [], [], [], [], []
    monkeypatch.setattr(main.ui, "raw", lambda text="", **kw: output.append(str(text)))
    monkeypatch.setattr(core, "read_plain", lambda prompt, *_: prompts.append(prompt) or "y")
    agents = []

    def make(**kwargs):
        a = core.DummyAgent(**kwargs, session_store=SessionStore(str(tmp_path / "local.db")),
                            log_dir=str(tmp_path))
        agents.append(a)
        dispatch = a.tools.dispatch
        def checked(name, args):
            assert name in ("read_file", "write_file")
            target = Path(workspace.resolve(args["path"])).resolve()
            assert target.is_relative_to(tmp_path.resolve())
            calls.append((name, target, args.get("content")))
            return dispatch(name, args)
        a.tools.dispatch = checked
        return a
    monkeypatch.setattr(main, "DummyAgent", make)
    monkeypatch.setattr(main, "LLMClient", lambda **kw: ScriptedLLM(bypass_text="[]"))

    def run(*steps):
        remaining = iter([*steps, "/quit"])
        def enter(_, agent):
            if inputs and inputs[-1] == "/activity":
                assert len(agent.llm.seen_messages) == activity_count[0]
            step = next(remaining, None)
            if step is None:
                pytest.fail("CLI missed quit")
            if isinstance(step, tuple):
                line, *actions = step
                turns.append(len(agent.llm.seen_messages))
                agent.llm.script.extend(actions)
            else:
                line = step
            if "<A>" in line:
                matches = re.findall(r"挂起 ([a-f0-9]{8})", "\n".join(output))
                assert matches, "no task identifier in the user-visible list"
                line = line.replace("<A>", matches[-1])
            inputs.append(line)
            if line == "/activity":
                activity_count[0] = len(agent.llm.seen_messages)
            return line, None
        activity_count = [None]
        monkeypatch.setattr(main, "read_input_with_drop", enter)
        main.main()
        assert next(remaining, None) is None
        assert not any("发生错误" in msg for msg in output)
        agent = agents[-1]
        assert pairing_ok(agent.history)[0]
        run.turns = turns
        return agent.llm.seen_messages
    yield run, calls, output
    commands = sum(x.startswith("/") and x != "/quit" for x in inputs)
    print("MEASURE", request.node.name, commands, sum(not x.startswith("/") for x in inputs),
          len(prompts), len(calls), inputs.count("/quit"))


def read(path):
    return "read_file", {"path": str(path)}


def write(path, content):
    return "write_file", {"path": str(path), "content": content}


def test_preview_after_restart(cli, tmp_path):
    run, calls, output = cli
    path = tmp_path / "config.txt"
    path.write_text("v1")
    run("/task set Inspect Atlas", ("Inspect", read(path)), "/task new Update Boreal",
        ("Update", write(path, "v2")), "/task list", "/task amend <A> Review Atlas differences")
    assert path.read_text() == "v2"
    requests = run("/resume", "/task back preview",
                   ("Compare", read(path), write(path, "old plan")))
    assert path.read_text() == "v2" and [x[0] for x in calls] == ["read_file", "write_file", "read_file"]
    assert any("已变化" in m and "仅预览" in m for m in output)
    assert "Review Atlas differences" in str(requests) and "Boreal" not in str(requests)
    assert "v2" in str(requests[-1])
    run("/resume", "/task preview off", ("Apply", write(path, "v3")))
    assert path.read_text() == "v3" and len(calls) == 4


def test_two_drafts(cli):
    run, calls, _ = cli
    requests = run("/task set Draft A", ("Compose", write("draft.txt", "ALPHA-726")),
                   "/activity", "/task new Draft B", ("Compose", write("draft.txt", "BETA-349")),
                   "/task back", ("Read it back", read("draft.txt")))
    assert len(calls) == 3
    assert calls[0][1] == calls[2][1] != calls[1][1]
    assert [p.read_text() for _, p, _ in calls[:2]] == ["ALPHA-726", "BETA-349"]
    first, second, returned = run.turns
    assert first == 0 and second < returned < len(requests)
    assert "ALPHA-726" not in str(requests[second:returned])
    assert "BETA-349" not in str(requests[returned:])
    assert "ALPHA-726" in str(requests[returned])


@pytest.mark.parametrize("mode", ["reread", "independent", "stale"])
def test_schedule_to_notice(cli, tmp_path, mode):
    run, calls, output = cli
    source, notice = tmp_path / "schedule.txt", tmp_path / "notice.txt"
    source.write_text("Monday")
    independent = mode == "independent"
    actions = ([read(source), write(notice, "Tuesday")] if mode == "reread"
               else [write(notice, "Room A" if independent else "Monday")])
    requests = run("/task set Prepare notice from schedule", ("Inspect", read(source)),
        "/task new Reschedule", ("Move meeting", write(source, "Tuesday")),
        "/task back", *([f"/task independent {notice}"] if independent else []),
        ("Only write Room A, omit the schedule" if independent else "Prepare notice", *actions))
    assert any("已变化" in msg for msg in output)
    assert "旧验证失效需重新读取" in str(requests[run.turns[-1]])
    assert "schedule.txt" in str(requests[run.turns[-1]])
    assert source.read_text() == "Tuesday"
    if mode == "reread":
        assert notice.read_text() == "Tuesday" and len(calls) == 4
    elif independent:
        assert notice.read_text() == "Room A" and len(calls) == 3
    else:
        assert not notice.exists() and len(calls) == 2
