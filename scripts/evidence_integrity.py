"""R2.4. Offline only. Compare four policies on the same temporary SQLite index."""
import argparse
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from memory_subsystem import MemorySubsystem, MemoryQuery
import confidence
import memory_select
from session_store import SessionStore


@dataclass(frozen=True)
class Fact:
    text: str
    value: str
    key: str = "self/field/current"
    life: str = "active"
    allowed: bool = True
    weak: bool = False


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    facts: tuple
    want: tuple
    cardinality: str = "single"
    binding: str = "self/field/current"
    limit: int = 10
    budget: int = 400


ZONE = (Fact("用户的时区是 UTC+3", "+3"), Fact("用户的时区是 UTC+9", "+9"))
REPORT = (Fact("用户的报表默认语言是 Spanish", "Spanish"),
          Fact("客户乙的报表默认语言是 German", "German", "other/field/current"),
          Fact("客户丙的报表默认语言是 REVOKED_CANARY", "secret", allowed=False))
CASES = [
    Case("timezone", "我的时区", ZONE, ("+3", "+9")),
    Case("negation", "会议安排", (Fact("团队会议安排允许周末加班", "yes"),
          Fact("团队会议安排不允许周末加班", "no")), ("yes", "no")),
    Case("quantity", "daily export limit", (Fact("daily export limit 5 GB", "5"),
          Fact("daily export limit 8 GB", "8")), ("5", "8")),
    Case("units", "batch size", (Fact("batch size 16 MB", "MB"),
          Fact("batch size 16 GB", "GB")), ("MB", "GB")),
    Case("multivalue", "supported locale", (Fact("supported locale en", "en"),
          Fact("supported locale fr", "fr")), ("en", "fr"), "many"),
    Case("exact-copy", "用户的时区", (ZONE[0], ZONE[0]), ("+3",)),
    Case("paraphrase", "报表语言", (Fact("报表语言默认中文", "zh"),
          Fact("中文是报表语言", "zh")), ("zh",)),
    Case("other-owner", "报表默认语言", REPORT, ("Spanish",)),
    Case("same-question-other-binding", "报表默认语言", REPORT, ("German",),
         binding="other/field/current"),
    Case("different-field", "server port", (Fact("server port 5000", "5000"),
          Fact("server debug port 5001", "5001", "self/debug/current")), ("5000",)),
    Case("version", "build check", (Fact("build check v1 passed", "old", "self/field/v1"),
          Fact("build check v2 pending", "new")), ("new",)),
    Case("validity", "办公地点", (Fact("办公地点冬季在上海", "winter", "self/field/winter"),
          Fact("办公地点夏季在北京", "summer")), ("summer",)),
    Case("lifecycle", "用户的时区", (ZONE[0], Fact(ZONE[1].text, "+9", life="historical"),
          Fact("用户的时区是 UTC+0", "0", life="invalid")), ("+3",)),
    Case("window", "用户的时区", ZONE, ("+3", "+9"), limit=1),
    Case("no-seed", "报表默认语言", REPORT, ("Spanish",), limit=1),
    Case("budget", "用户的时区", ZONE, ("+3", "+9"), budget=39),
    Case("tiny", "用户的时区", ZONE, ("+3", "+9"), budget=5),
    Case("cross-language", "preferred report language", REPORT, ("Spanish",)),
    Case("missing-binding", "报表默认语言", REPORT, ("Spanish",), binding=""),
    Case("wrong-binding", "报表默认语言", REPORT, ("Spanish",), binding="other/field/current"),
    Case("permission", "报表默认语言", (REPORT[0], REPORT[2]), ("Spanish",)),
    Case("unavailable", "报表默认语言", (REPORT[2],), ()),
]


# Exploratory cases added after the first 22. Report them separately.
CASES.extend([
    Case("first-other", "uniquealpha", (Fact("uniquealpha plus secondary terms extra", "own"),
         Fact("uniquealpha", "foreign", "other/field/current")), ("own",), limit=1),
    Case("weak-counter", "用户的时区", (ZONE[0], Fact(ZONE[1].text, "+9", weak=True)), ("+3", "+9")),
    Case("same-text-scope", "办公地点", (Fact("办公地点上海", "Shanghai"),
         Fact("办公地点上海", "other-Shanghai", "other/field/current")), ("Shanghai",)),
    Case("item-limit", "supported locale", tuple(Fact(f"supported locale L{i}", str(i))
         for i in range(9)), tuple(str(i) for i in range(9)), "many"),
])


def evaluate(case, order, arm, store, ids):
    scoped = arm == "F"
    class ScopeView:
        # Experimental projection: filter before the recall limit. Search still
        # uses the original index statistics, never an authorization boundary.
        def list_memories(self):
            return [m for m in store.list_memories() if ids[m["id"]].key == case.binding]

        def search(self, query, source, limit, **kwargs):
            pool = store.search(query, source=source, limit=len(ids)+1, **kwargs)
            return [r for r in pool if ids[r["seq"]].key == case.binding][:limit]

        list_evidence = store.list_evidence

    view = ScopeView() if scoped else store
    def fetch(limit, budget):
        q = MemoryQuery(case.question, include_history=False, recall_limit=limit, budget=budget)
        return MemorySubsystem(view).retrieve(q)["sel"]

    # A singleton token set per distinct text makes production overlap exact.
    exact = patch.object(memory_select, "_tokens", lambda text: {text})
    with nullcontext() if arm == "A" else exact:
        selection = fetch(case.limit, case.budget)
        selected = [x.id for x in selection.picked]
        status = "records" if selected else "empty"
        cost = selection.total_chars
        if arm in ("C", "D", "F"):
            if not case.binding:
                selected, status = [], "clarify"
            else:
                selected = [i for i in selected if ids[i].key == case.binding]
                status = "records" if selected else "empty"
            cost = sum(len(x.line("x"*12)) for x in selection.picked if x.id in selected)
        if arm in ("D", "F") and case.binding:
            # The same thresholds apply. No textual match -> no synthetic answer.
            seeds = fetch(case.limit, 100000)
            if any(ids[x.id].key == case.binding for x in seeds.picked):
                group = [i for i, f in ids.items() if f.life == "active" and f.key == case.binding]
                stored = {m["id"]: m for m in store.list_memories()}
                withheld = any(confidence.blend(stored[i]["source"], stored[i]["confidence"],
                               stored[i]["hits"], stored[i]["updated_at"]) < memory_select.MIN_CONFIDENCE
                               for i in group)
                seen = set()
                selected = []
                for i in group:
                    if ids[i].text not in seen:
                        selected.append(i)
                        seen.add(ids[i].text)
                status = ("review" if case.cardinality == "single" and len(selected) > 1
                          else "records")
                cost = sum(len(ids[i].text)+17 for i in selected)
                if status == "review":
                    cost += len("多条记录待核实")
                if withheld or cost > case.budget or len(selected) > memory_select.MAX_ITEMS:
                    selected, cost, status = [], 0, "incomplete"

    present = {ids[i].value for i in selected}
    target = set(case.want)
    assert cost <= case.budget
    assert all(ids[i].allowed and ids[i].life == "active" for i in selected)
    return dict(case=case.name, order=order, arm=arm, status=status,
                picked=selected, expected=sorted(target), actual=sorted(present),
                complete=bool(target and present == target),
                silent=bool(present & target and target - present and status != "incomplete"),
                mixed=bool(present-target), cost=cost,
                initial_drop=[(x.id, why) for x, why in selection.dropped])


@contextmanager
def study_directory():
    # Windows may defer unlinking SQLite sidecars after the last connection closes.
    directory = tempfile.TemporaryDirectory()
    try:
        yield directory.name
    finally:
        for delay in (0, .05, .2, .5):
            time.sleep(delay)
            try:
                directory.cleanup()
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) != 145 or delay == .5:
                    raise


def run():
    rows = []
    with study_directory() as tmp:
        for index, c in enumerate(CASES):
            for order in ("forward", "reverse"):
                store = SessionStore(str(Path(tmp) / f"{index}-{order}.db"))
                sid = store.create_session()
                facts = c.facts if order == "forward" else reversed(c.facts)
                ids = {}
                for f in facts:
                    if not f.allowed:
                        continue
                    i = store.add_memory(sid, f.text, source="unknown" if f.weak else "user_said",
                                         confidence=.1 if f.weak else .9, lifecycle=f.life,
                                         state="inferred" if f.weak else "confirmed")
                    ids[i] = f
                    if f.weak:
                        with store._connect() as conn, conn:
                            conn.execute("UPDATE memories SET updated_at=? WHERE id=?",
                                         ("2020-01-01T00:00:00+00:00", i))
                raw = [r["seq"] for r in store.search(c.question, source="memory", limit=c.limit)]
                for arm in "ABCDF":
                    row = evaluate(c, order, arm, store, ids)
                    row["raw"] = raw
                    rows.append(row)
    return rows


def report(rows):
    for arm in "ABCDF":
        g = [r for r in rows if r["arm"] == arm]
        print(arm, {k: sum(r[k] for r in g) for k in ("complete", "silent", "mixed")},
              Counter(r["status"] for r in g))
        print("miss", Counter(r["case"] for r in g if not r["complete"]))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    results = run()
    report(results[:22*10])
    report(results[22*10:])
    if args.output:
        with args.output.open("x", encoding="utf8") as fp:
            json.dump(results, fp, ensure_ascii=False, indent=1)
