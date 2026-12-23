"""Offline fixture and instrumentation checks. Never run a sample through a model."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as Obj

from capture import Recorder
from prepare import GROUPS, SPLITS, check, prepare, verify_copy


def exercise(folder):
    recorder = Recorder(folder)
    busy = Obj(_phase="fixture", submit=lambda line: "ok")

    def fake_chat(**kwargs):
        busy.submit("/p")

    agent = Obj(_input_source=Obj(busy=busy),
                llm=Obj(chat=fake_chat, last_usage=Obj(prompt_tokens=9, completion_tokens=3)),
                tools=Obj(dispatch=lambda name, args: "ok"))
    recorder.attach(agent)
    agent.llm.chat(tools=["fixture"])
    agent.tools.dispatch("fixture", {})
    agent.llm.last_usage = None
    agent.llm.chat()
    summary = recorder.finish()
    check(summary["tokens"] is None and summary["model_returns"] == 2, "usage")
    check([r["during_main"] for r in summary["busy_inputs"]] == [True, False], "timing")
    check(not any(summary["file_match"].values()), "unexecuted files")
    for operation in (lambda: Recorder(folder), lambda: verify_copy(folder / "app")):
        try:
            operation()
        except ValueError:
            pass
        else:
            raise AssertionError("replay or drift accepted")
        (folder / "app" / "main.py").write_bytes(b"changed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="b03-check-") as tmp:
        ids = set()
        for split in SPLITS:
            for group in GROUPS:
                folder = Path(tmp) / (split + "-" + group)
                card = prepare(folder, split, group)
                meta = json.loads((folder / "session.json").read_bytes())
                check(bool(meta["attempt"]) == (group == "recover"), "pending")
                check(meta["session"] not in ids, "shared session")
                ids.add(meta["session"])
                before = card["event"] if group == "recover" else card["initial"]["a"]
                check((folder / "app/garage/a.txt").read_text(encoding="utf-8") == before, "seed")
                if group == "stop" and split == "dev":
                    exercise(folder)
                print(split, group, "fixture OK")
