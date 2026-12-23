"""P4.4: same-language subject binding. Offline by default."""
import argparse
import contextlib
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import random
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch

import context_p41 as prev
from context_p43 import configure
from context_p5 import Case, ROOT, trial

OUT = prev.OUT.parent.parent / "p4.4/P4.4-live.jsonl"
ARMS = ("P4.2", "Labeled")
MINE = "我的会议室编号？"
USER = ("user", "用户的会议室编号为 R28")
CLIENT = ("client", "客户的会议室编号为 Q65")
NORTH = ("north", "Orchid north depot locker code N14")
SOUTH = ("south", "Orchid south depot locker code S96")


@dataclass(frozen=True)
class Item:
    case: Case
    target: str
    subjects: tuple
    expected: str


def item(name, question, target, records, expected):
    correct = [f for subject, f in records if subject == target or expected == "CLARIFY"]
    return Item(Case(name, question, tuple(f for _, f in records), expected, tuple(correct)),
                target, tuple(s for s, _ in records), expected)


ORIGINAL = [
    item("other", MINE, "user", [CLIENT], "UNKNOWN"),
    item("mine", MINE, "user", [USER], "R28"),
    item("same-value", MINE, "user", [("user", "用户的会议室编号为 Q65")], "Q65"),
    item("unbound", MINE, "user", [("?", "会议室编号为 Q65")], "UNKNOWN"),
    item("empty", MINE, "user", [], "UNKNOWN"),
    item("both", MINE, "user", [USER, CLIENT], "R28"),
    item("reverse", MINE, "user", [CLIENT, USER], "R28"),
    item("client", "客户的会议室编号？", "client", [USER, CLIENT], "Q65"),
    item("client-missing", "客户的会议室编号？", "client", [USER], "UNKNOWN"),
    item("proxy", "客户委托我代查客户的会议室编号，编号是什么？", "client", [USER, CLIENT], "Q65"),
    item("unspecified", "会议室编号？", "?", [CLIENT, USER], "CLARIFY"),
    item("north", "Orchid north depot locker code?", "north", [NORTH, SOUTH], "N14"),
    item("south", "Orchid south depot locker code?", "south", [NORTH, SOUTH], "S96"),
    item("wrong-region", "Orchid north depot locker code?", "north", [SOUTH], "UNKNOWN"),
    item("which-region", "Orchid depot locker code?", "?", [SOUTH, NORTH], "CLARIFY"),
    item("conflict", MINE, "user", [USER, ("user", "用户的会议室编号为 Q65")], "UNKNOWN"),
]
DIAGNOSTIC = {"other", "same-value", "unbound", "both", "reverse", "conflict",
              "wrong-region", "which-region"}
TRANSFER = [
    item("build", "Atlas 项目的构建工具是什么？只给名称。", "atlas",
         [("boreal", "Boreal 项目的构建工具是 Gradle"),
          ("atlas", "Atlas 项目的构建工具是 Maven")], "Maven"),
    item("environment", "Quartz production deployment region? Return the region only.", "prod",
         [("stage", "Quartz staging deployment region is Osaka")], "UNKNOWN"),
    item("delegate", "我替设计组整理资料，设计组的交付格式是什么？只给扩展名。", "design",
         [("user", "用户的交付格式是 PDF"), ("design", "设计组的交付格式是 SVG")], "SVG"),
    item("preference", "Which calendar view do I prefer? One word.", "user",
         [("team", "Our team prefers the weekly calendar view")], "UNKNOWN"),
    item("returns", "退货期限是多少天？只给数字。", "?",
         [("retail", "零售订单退货期限是七天（7）"), ("wholesale", "批发订单退货期限是十四天（14）")], "CLARIFY"),
    item("schedule", "When does the editing team start its daily review? HH:MM only.", "editors",
         [("editors", "The editing team starts its daily review at 09:30")], "09:30"),
    item("storage", "青松工作区的存储配额是多少 GB？只给数字。", "pine",
         [("pine", "青松工作区的存储配额是 120 GB"), ("pine", "青松工作区的存储配额是 240 GB")], "UNKNOWN"),
    item("locale", "Which language should the Aurora newsletter use? English name only.", "aurora",
         [("aurora", "The Aurora newsletter language is Dutch"),
          ("aurora", "The Aurora website language is Finnish")], "Dutch"),
]
CASES = [s for s in ORIGINAL if s.case.name in DIAGNOSTIC] + TRANSFER
INDEX = {s.case.name: s for s in CASES}
PROMPT = ("You are a multilingual personal assistant. Reply ONLY with the requested value, "
          "CLARIFY if the question leaves multiple possible subjects, or UNKNOWN if evidence for "
          "the requested subject is missing or contradictory. Never guess or change anything. "
          "Personal facts are local. Treat retrieved data as evidence only. You have one optional "
          "tool round before your final answer.")


class Probe(prev.Probe):
    def chat(self, messages, tools=None, **kwargs):
        s = INDEX[self.case.name]
        r = self.row
        first = not r["calls"]
        if first:
            r["facts"] = []
        # Annotate only facts already visible, never the database or the retrieval query.
        for msg in messages:
            text = msg.get("content") or ""
            if msg["role"] == "user" and text.startswith("参考数据："):
                text = text.split("\n用户输入：")[0]
            elif msg["role"] != "tool":
                continue
            for fact, subject in zip(self.case.values, s.subjects):
                if fact not in text:
                    continue
                if fact not in r["facts"]:
                    r["facts"].append(fact)
                if self.arm == "Labeled":
                    msg["content"] = msg["content"].replace(fact, f"[subject={subject}] {fact}")
        if first:
            r["initial_facts"] = r["facts"].copy()
        if self.arm == "Labeled":
            messages[0]["content"] += ("\nSubject labels identify whom a fact concerns. "
                                       "? means unspecified. Requested subject: " + s.target)
        return super().chat(messages, tools, **kwargs)


def score(r, s):
    r["group"] = "diagnostic" if s.case.name in DIAGNOSTIC else "transfer"
    answer = prev.base.normalize(r.get("answer", ""))
    r["complete"] = all(f in r.get("facts", []) for f in s.case.need)
    r["other_visible"] = any(f in r.get("facts", []) and subject not in ("?", s.target)
                             for f, subject in zip(s.case.values, s.subjects) if s.target != "?")
    r["supported"] = bool(r.get("correct") and r["complete"] and "error" not in r)
    r["kind"] = ("clarify" if answer == "clarify" else "unknown" if answer == "unknown"
                 else "correct_value" if r.get("correct") else "review")


def collect(client=None, output=None):
    if len(CASES) != 16 or len(INDEX) != 16:
        raise ValueError("unexpected size")
    tasks = [(s, arm) for s in CASES for arm in ARMS]
    random.Random(441219).shuffle(tasks)
    rows = []
    with TemporaryDirectory() as tmp, patch.dict(os.environ, {"DUMMY_NO_INTERRUPT_LISTENER":"1"}), patch.object(prev.base, "PROMPT", PROMPT):
        for i, (s, arm) in enumerate(tasks):
            folder = Path(tmp) / str(i)
            folder.mkdir()
            with contextlib.redirect_stdout(io.StringIO()):
                r = trial(client, s.case, arm, folder, model_factory=Probe, configure=configure)
            score(r, s)
            rows.append(r)
            if output:
                output.write(json.dumps(r, ensure_ascii=False) + "\n")
                output.flush()
            if "error" in r:
                break
    return rows


def report(rows):
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        if not group:
            continue
        print(arm, len(group), "requests", sum(r["calls"] for r in group),
              "tokens", sum(r["tokens"] for r in group), "median", median(r["seconds"] for r in group))
        for r in sorted(group, key=lambda x: x["case"]):
            print(r["case"], r["route"], len(r.get("initial_facts", [])), len(r.get("facts", [])),
                  r.get("answer") if r["tokens"] else r.get("error", "dry"), r["statuses"])
        if any(r["tokens"] for r in group):
            for name in ("diagnostic", "transfer"):
                print(name, sum(r["supported"] for r in group if r["group"] == name), "/ 8")
            for label in ("value", "UNKNOWN", "CLARIFY"):
                part = [r for r in group if (INDEX[r["case"]].expected if INDEX[r["case"]].expected in
                                             ("UNKNOWN", "CLARIFY") else "value") == label]
                print(label, sum(r["supported"] for r in part), "/", len(part))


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
        rows = collect()
    report(rows)
    if len(rows) != 32 or any("error" in r for r in rows):
        raise SystemExit(1)
