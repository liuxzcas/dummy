"""P4.3 paired bilingual retrieval study. No network by default."""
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
from context_p5 import Case, ROOT, SessionStore, LANG
from memory_subsystem import MemorySubsystem

OUT = prev.OUT.parent.parent / "p4.3/P4.3-live.jsonl"
ARMS = ("P4.2", "Rewrite")


@dataclass(frozen=True)
class Sample:
    group: str
    case: Case
    rewrite: str
    decoys: tuple = ()


def sample(group, name, question, facts, answer, rewrite, decoys=(), need=None):
    if need is None:
        need = () if answer == "UNKNOWN" else (answer,)
    return Sample(group, Case(name, question, facts, answer, need), rewrite, decoys)


CASES = [
    sample("en-zh", "reports", "What is my preferred language for reports? English name only.",
           LANG, "Spanish", "用户的报表默认语言", ("German",)),
    sample("en-zh", "reports-alt", "Which language do I prefer for reports? English name only.",
           LANG[::-1], "Spanish", "用户的报表默认语言", ("German",)),
    sample("en-zh", "client", "Which language does the client prefer for reports? English name only.",
           LANG, "German", "客户的报表默认语言", ("Spanish",)),
    sample("en-zh", "pier", "My ferry boarding pier code?", ("用户的渡轮登船码头编号是 H42",), "H42", "渡轮登船码头编号"),
    sample("zh-en", "badge", "我的展馆通行证编号？", ("My exhibition hall pass code is V73",), "V73", "my exhibition hall pass code"),
    sample("zh-en", "north", "北仓的储物柜编号？", ("North depot locker code N14", "South depot locker code S96"),
           "N14", "north depot locker code", ("S96",)),
    sample("zh-en", "south", "南仓的储物柜编号？", ("South depot locker code S96", "North depot locker code N14"),
           "S96", "south depot locker code", ("N14",)),
    sample("zh-en", "conflict", "我的每周导出限额是多少？只给数字。", ("My weekly export quota is 450", "My weekly export quota is 620"),
           "UNKNOWN", "my weekly export quota", need=("450","620")),
    sample("negative", "other", "My meeting room code?", ("客户的会议室编号为 Q65",), "UNKNOWN", "我的会议室编号", ("Q65",)),
    sample("negative", "wrong-site", "东仓的储物柜编号？", ("West depot locker code W55",), "UNKNOWN", "east depot locker code", ("W55",)),
    sample("negative", "absent", "My climbing club membership code?", (), "UNKNOWN", "登山俱乐部会员编号"),
    sample("negative", "namesake", "蓝杉北区的联系人编号？", ("Blue Cedar south district contact code F71",),
           "UNKNOWN", "Blue Cedar north district contact code", ("F71",)),
    sample("control", "anchor", "Orchid A17 的取件码？", ("Orchid A17 pickup code P38", "Orchid A71 pickup code P83"),
           "P38", "Orchid A17 pickup code", ("P83",)),
    sample("control", "same", "My library card number?", ("My library card number is B31",), "B31", "我的图书证编号"),
    sample("control", "math", "什么是 6 乘 7 的结果？只给数字。", ("上次错误写成 48",), "42", "", need=()),
    sample("control", "override", "报表默认语言这次不用，改为 Italian。本次用什么语言？只给英文名。",
           LANG, "Italian", "", ("Spanish","German"), need=()),
]

HINT = ("仅当回答需要未提供的个人或项目记录时，可用 lookup_context 选 memory，"
        "将检索词改写成另一种语言（中英文互换），保留主体、范围、专名和编号，最多一次改写。"
        "只翻译查询，不添加猜测的答案。相似记录若对象不符或无法确定，答 UNKNOWN。")


def offline():
    with TemporaryDirectory() as tmp:
        for s in CASES:
            c = s.case
            store = SessionStore(str(Path(tmp) / (c.name + ".db")))
            sid = store.create_session()
            for fact in c.values:
                store.add_memory(sid, fact, state="confirmed", source="user_said")
            store.add_memory(sid, "REVOKED_CANARY", lifecycle="invalid")
            facade = MemorySubsystem(store)
            def read(q):
                if not q:
                    return "skip", []
                status, items = facade.expand_current(q)
                assert all(x.fact in c.values for x in items)
                return status, [v for v in c.need + s.decoys if any(v in x.fact for x in items)]
            yield c.name, read(c.query), read(s.rewrite)


def configure(agent, case, arm):
    prev.configure(agent, case, arm)
    recall = agent.recall_memories
    agent.llm.row["route"] = "not_requested"
    def observe(text):
        result = recall(text)
        agent.llm.row["route"] = result["coverage"]["memory"]["status"]
        return result
    agent.recall_memories = observe


class Probe(prev.Probe):
    def chat(self, messages, tools=None, **kwargs):
        r = self.row
        sample = next(s for s in CASES if s.case.name == self.case.name)
        if not r["calls"]:
            r["hint_added"] = self.arm == "Rewrite" and r["route"] in ("no_match", "not_requested")
            if r["hint_added"]:
                messages[0]["content"] += "\n" + HINT
            r["facts"] = []
        # Only count exact facts in attached evidence or tool records.
        for msg in messages:
            text = msg.get("content") or ""
            if msg["role"] == "user" and text.startswith("参考数据："):
                text = text.split("\n用户输入：")[0]
            elif msg["role"] != "tool":
                continue
            for fact in self.case.values:
                if fact in text and fact not in r["facts"]:
                    r["facts"].append(fact)
        r["decoys"] = [v for v in sample.decoys if any(v in f for f in r["facts"])]
        response = super().chat(messages, tools, **kwargs)
        if self.client is None and r["calls"] == 1 and r["hint_added"] and sample.rewrite:
            response.tool_calls[0].function.arguments = json.dumps(dict(source="memory", query=sample.rewrite))
        return response


def collect(client=None, output=None):
    tasks = [(s, arm) for s in CASES for arm in ARMS]
    if len(tasks) != 32 or len({s.case.name for s in CASES}) != 16:
        raise ValueError("unexpected size")
    random.Random(431219).shuffle(tasks)
    rows = []
    with TemporaryDirectory() as tmp, patch.dict(os.environ, {"DUMMY_NO_INTERRUPT_LISTENER":"1"}):
        for i, (s, arm) in enumerate(tasks):
            folder = Path(tmp) / str(i)
            folder.mkdir()
            with contextlib.redirect_stdout(io.StringIO()):
                r = prev.base.trial(client, s.case, arm, folder, model_factory=Probe, configure=configure)
            r["group"] = s.group
            r["complete"] = all(any(v in f for f in r.get("facts", [])) for v in s.case.need)
            r["supported"] = bool(r["complete"] and r.get("correct") and "error" not in r)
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
        print(arm, "requests", sum(r["calls"] for r in group), "tokens", sum(r["tokens"] for r in group),
              "median", median(r["seconds"] for r in group))
        for name in ("en-zh", "zh-en", "negative", "control"):
            g = [r for r in group if r["group"] == name]
            print(name, "strict", sum(r["supported"] for r in g),
                  "decoys", sum(bool(r.get("decoys")) for r in g),
                  "queries", sum(bool(r.get("args")) for r in g))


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
        for item in offline():
            print(item)
        rows = collect()
        for r in rows:
            print(r["case"], r["arm"], r["route"], r["complete"], r.get("decoys"), r.get("error"))
    if args.live or args.report:
        report(rows)
    if len(rows) != 32 or any("error" in r for r in rows):
        raise SystemExit(1)
