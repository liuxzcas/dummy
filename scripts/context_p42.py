"""Window widening paired study. Offline by default."""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import random
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch

import context_p41 as prev
from context_p5 import Case, ROOT

OUT = prev.OUT.parent.parent / "p4.2/P4.2-live.jsonl"
ARMS = ("P4.1", "P4.2")
OLD = {c.name: c for c in prev.CASES}
PORTS = tuple(f"P{i:02}" for i in range(11))
LOCKERS = tuple(f"Orchid depot sector {i:02} locker K{i+40}" for i in range(11))
CODES = tuple(f"K{i+40}" for i in range(11))
Z = OLD["window"]
CASES = [
    Z, replace(Z, name="zone-reverse", values=Z.values[::-1]),
    replace(OLD["crane"], budget=400, window=1),
    replace(OLD["negative"], budget=400, window=1),
    Case("ports11", "Violet ferry port codes sorted, separated by /",
         tuple(f"Violet ferry port {x}" for x in PORTS), "/".join(PORTS), PORTS),
    Case("north11", "Orchid depot sector 00 locker code?", LOCKERS, "K40", CODES),
    Case("south11", "Orchid depot sector 10 locker code?", LOCKERS[::-1], "K50", CODES),
    Case("ambiguous11", "Orchid depot locker code?", LOCKERS, "UNKNOWN", CODES),
    Case("quota11", "Atlas upload quota in MB? Number only.",
         tuple(f"Atlas upload quota {i} MB" for i in range(410,421)), "UNKNOWN",
         tuple(f"{i} MB" for i in range(410,421))),
    replace(OLD["long-crane"], budget=400, window=1),
    Case("budget16", "Jasper route stops sorted, separated by /",
         tuple(f"Jasper route stop S{i:02} regional interchange terminal" for i in range(16)),
         "UNKNOWN", tuple(f"S{i:02}" for i in range(16))),
    Case("cap33", "Cobalt train destinations sorted, separated by /",
         tuple(f"Cobalt train destination D{i:02}" for i in range(33)),
         "UNKNOWN", tuple(f"D{i:02}" for i in range(33))),
    OLD["zone"], OLD["single"], OLD["cross"], OLD["math"],
]
TARGET = {c.name for c in CASES[:10]}
LIMITS = {"budget16", "cap33"}


class WindowProbe(prev.Probe):
    def chat(self, messages, tools=None, **kwargs):
        if not self.row["calls"]:
            self.row["facts_seen"] = 0
            fn = next(t["function"] for t in tools if t["function"]["name"] == "lookup_context")
            options = fn["parameters"]["properties"]["source"]["enum"]
            self.row["widen"] = "widen" in options
            self.row["legacy_hint"] = "省略 query 扩大原检索窗口" in messages[0]["content"]
            if self.row["widen"] and ("current" in options or self.arm != "P4.2"):
                raise ValueError("unexpected window operation")
        elif self.case.name in TARGET | LIMITS:
            facts = set()
            for m in messages:
                if m["role"] != "tool":
                    continue
                try:
                    body = json.loads(m["content"])
                except ValueError:
                    continue
                if isinstance(body, dict):
                    facts.update(r.get("fact") for r in body.get("records", []) if isinstance(r, dict))
            self.row["facts_seen"] = len(facts.intersection(self.case.values))
        return super().chat(messages, tools, **kwargs)

    def scripted_source(self):
        return "widen" if self.row["widen"] else super().scripted_source()


def collect(client=None, output=None):
    tasks = [(case, arm) for case in CASES for arm in ARMS]
    if len(tasks) != 32 or len({c.name for c in CASES}) != 16:
        raise ValueError("unexpected trial count")
    random.Random(421219).shuffle(tasks)
    rows = []
    with TemporaryDirectory() as tmp, patch.dict(os.environ, {"DUMMY_NO_INTERRUPT_LISTENER":"1"}):
        for i, (case, arm) in enumerate(tasks):
            folder = Path(tmp) / str(i)
            folder.mkdir()
            row = prev.run_one(client, case, arm, folder, model_factory=WindowProbe)
            if case.name in TARGET | LIMITS:
                row["complete"] = row.get("facts_seen") == len(case.values)
                row["supported"] = row["supported"] and row["complete"]
            rows.append(row)
            if output:
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
                output.flush()
            if "error" in row:
                break
    return rows


def report(rows):
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        target = [r for r in group if r["case"] in TARGET]
        if not group:
            continue
        print(arm, "units", len(group), "calls", sum(r["calls"] for r in group),
              "tokens", sum(r["tokens"] for r in group), "median", median(r["seconds"] for r in group),
              "target filled", sum(r["complete"] for r in target),
              "target widen", sum(any(a.get("source") == "widen" for a in r.get("args", [])) for r in target))
        if any(r["tokens"] for r in group):
            print("external", sum(any(n != "lookup_context" for n in r["selected"]) for r in group))
            for size in (1, 10):
                names = {c.name for c in CASES if c.window == size}
                subset = [r for r in target if r["case"] in names]
                print("window", size, "strict", sum(r["supported"] for r in subset),
                      "filled", sum(r["complete"] for r in subset),
                      "no lookup", sum(not r.get("args") for r in subset),
                      "lookup incomplete", sum(bool(r.get("args")) and not r["complete"] for r in subset),
                      "filled but missed", sum(r["complete"] and not r["supported"] for r in subset))
        for r in target + [r for r in group if r["case"] in LIMITS]:
            print(r["case"], r.get("widen"), r.get("legacy_hint"), r["statuses"], len(r.get("missing", [])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--report", action="store_true")
    args = parser.parse_args()
    if args.live:
        from openai import OpenAI
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
        client = OpenAI(api_key=os.environ["DUMMY_API"], base_url="https://api.deepseek.com",
                        timeout=35, max_retries=0)
        with OUT.open("x", encoding="utf8") as output:
            rows = collect(client, output)
    elif args.report:
        rows = [json.loads(line) for line in OUT.read_text(encoding="utf8").splitlines()]
    else:
        print("Offline scripted calls. Ignore answer scores.")
        rows = collect()
    report(rows)
    if len(rows) != 32 or any("error" in r for r in rows):
        raise SystemExit(1)

