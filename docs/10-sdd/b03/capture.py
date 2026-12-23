"""Observer for the isolated CLI. No network client or live launcher."""
import json
from pathlib import Path
from threading import Lock
from time import perf_counter_ns

from prepare import check, dump, verify_copy


class Recorder:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.card = json.loads((self.folder / "card.json").read_bytes())
        verify_copy(self.folder / "app")
        self.log = self.folder / "events.jsonl"
        check(self.log.stat().st_size == 0, "existing events")
        self.lock = Lock()
        self.start = perf_counter_ns()
        self.main = False
        self.event("start", split=self.card["split"], group=self.card["group"])

    def event(self, kind, **data):
        with self.lock:
            row = dict(kind=kind, ns=perf_counter_ns() - self.start, during_main=self.main, data=data)
            with self.log.open("a", encoding="utf-8") as out:
                print(json.dumps(row, ensure_ascii=False), file=out)
            if kind == "model_start":
                self.main = data["primary"]
            elif kind == "model_end":
                self.main = False

    def attach(self, agent):
        # Install before the first user turn. Persist no messages, credentials or tool arguments.
        busy = agent._input_source.busy
        submit, chat, dispatch = busy.submit, agent.llm.chat, agent.tools.dispatch

        def receive(line):
            label = line if line in ("/p", "/pause") else (
                "scripted" if line == self.card["event"] else "other")
            self.event("input", label=label, phase=busy._phase)
            answer = submit(line)
            self.event("feedback", accepted=bool(answer), label=label)
            return answer

        def request(*args, **kwargs):
            self.event("model_start", primary=bool(kwargs.get("tools")), phase=busy._phase)
            usage = None
            try:
                response = chat(*args, **kwargs)
                usage = agent.llm.last_usage
                return response
            finally:
                self.event("model_end", prompt=getattr(usage, "prompt_tokens", None),
                           completion=getattr(usage, "completion_tokens", None))

        def execute(name, arguments):
            self.event("tool_start", name=name)
            try:
                return dispatch(name, arguments)
            finally:
                self.event("tool_end", name=name)

        busy.submit, agent.llm.chat, agent.tools.dispatch = receive, request, execute

    def finish(self):
        self.event("end")
        verify_copy(self.folder / "app")
        rows = [json.loads(line) for line in self.log.read_bytes().splitlines()]
        files = {}
        for key, expected in self.card["expected"].items():
            path = self.folder / "app" / "garage" / (key + ".txt")
            text = path.read_text(encoding="utf-8") if path.is_file() and not path.is_symlink() else None
            files[key] = text is not None and text.removesuffix("\n") == expected
        calls = [r["data"] for r in rows if r["kind"] == "model_end"]
        tokens = [n for c in calls for n in (c["prompt"], c["completion"])]
        summary = dict(file_match=files, model_returns=len(calls),
                       tokens=sum(tokens) if None not in tokens else None,
                       elapsed_ms=rows[-1]["ns"] / 1e6,
                       busy_inputs=[r for r in rows if r["kind"] == "input"])
        dump(self.folder / "observations.json", summary)
        return summary
