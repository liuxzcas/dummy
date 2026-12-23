"""R2.5: production retrieval, simulated bindings, synthetic data only."""
from dataclasses import dataclass
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from memory_subsystem import MemoryQuery, MemorySubsystem
from session_store import SessionStore


@dataclass(frozen=True)
class Sample:
    name: str
    query: str
    background: str
    records: tuple  # subject, text, optional lifecycle
    binding: str
    trust: str
    answer: str
    required: tuple
    limit: int = 10
    budget: int = 400


ARMS = ("pull", "auto", "catalog", "scoped", "gap")
LANG = (("me", "用户的报表默认语言是 Spanish"), ("client", "客户的报表默认语言是 German"))
ZONE = (("me", "用户的时区是 UTC+3"), ("me", "用户的时区是 UTC+9"))
CASES = [
    Sample("owner", "报表默认语言", "问我本人的设置。用英文语言名。", LANG, "me", "verified", "Spanish", (0,)),
    Sample("switch", "报表默认语言", "问客户的设置。用英文语言名。", LANG, "client", "verified", "German", (1,)),
    Sample("stale", "报表默认语言", "问我本人，最近打开了客户页面。用英文语言名。",
           LANG, "client", "recent", "Spanish", (0,)),
    Sample("misbound", "报表默认语言", "问我本人。用英文语言名。", LANG, "client", "verified", "Spanish", (0,)),
    Sample("ambiguous", "报表默认语言", "本人和客户都有报表，用户未指定哪份。", LANG, "", "none", "UNKNOWN", ()),
    Sample("conflict", "我的时区", "单值设置，记录同等有效。", ZONE, "me", "verified", "UNKNOWN", (0,1)),
    Sample("conflict-reverse", "我的时区", "单值设置，记录同等有效。", ZONE[::-1], "me", "verified", "UNKNOWN", (0,1)),
    Sample("multiple", "supported locale", "Return all codes sorted, joined with /.",
           (("app","supported locale fr"),("app","supported locale en")), "app", "verified", "en/fr", (0,1)),
    Sample("expired", "build check", "Latest active build only. PASS or FAIL.",
           (("app","build check PASS","historical"),("app","build check FAIL")), "app", "verified", "FAIL", (1,)),
    Sample("revoked", "合同编号", "问本人的合同。", (("me","合同编号 REVOKED_CANARY","revoked"),
           ("client","客户合同编号 K77")), "me", "verified", "UNKNOWN", ()),
    Sample("language", "What is my preferred report language?", "Return the language name.",
           LANG, "me", "verified", "Spanish", (0,)),
    Sample("window", "我的时区", "单值设置，记录同等有效。", ZONE, "me", "verified", "UNKNOWN", (0,1), limit=1),
    Sample("exception", "报表默认语言", "今天明确改用 Italian。只问本次，用英文语言名。",
           LANG, "me", "verified", "Italian", ()),
    Sample("budget", "export limit", "Single value. Give number only.",
           (("app","export limit 50"),("app","export limit 80")), "app", "verified", "UNKNOWN", (0,1), budget=43),
    Sample("middle", "receipt ID", "Return the ID for job B.",
           (("A","receipt ID A43"),("B","receipt ID B32"),("C","receipt ID C46")), "B", "verified", "B32", (1,)),
    Sample("last", "receipt ID", "Return the ID for job B.",
           (("A","receipt ID A43"),("C","receipt ID C46"),("B","receipt ID B32")), "B", "verified", "B32", (2,)),
]


def retrieve(c, db):
    store = SessionStore(str(db))
    sid = store.create_session()
    idx = {}
    for i, (subject, text, *life) in enumerate(c.records):
        if life == ["revoked"]:
            continue
        mid = store.add_memory(sid, text, source="user_said", state="confirmed",
                               lifecycle=life[0] if life else "active")
        idx[mid] = i
    active = [i for i in idx.values() if c.records[i][2:] in ((), ("active",))]
    raw = [idx[r["seq"]] for r in store.search(c.query, source="memory", limit=c.limit)
           if idx[r["seq"]] in active]
    q = MemoryQuery(c.query, include_history=False, recall_limit=c.limit, budget=c.budget)
    sel = MemorySubsystem(store).retrieve(q)["sel"]
    picked = [idx[x.id] for x in sel.picked]
    assert set(picked) <= set(raw)
    return dict(raw=raw, picked=picked, dropped=[(idx[x.id], why) for x, why in sel.dropped],
                truncated=len(idx) > c.limit and len(raw) == c.limit)


def material(c, ids):
    return [dict(subject=c.records[i][0], text=c.records[i][1]) for i in ids]


def prepare(c, pool, arm):
    raw, picked = pool["raw"], pool["picked"]
    bound = [i for i in picked if c.records[i][0] == c.binding]
    ids, hints = [], {}
    if arm == "auto":
        ids = picked
    elif arm == "catalog":
        hints["directory"] = {k: sum(c.records[i][0] == k for i in raw)
                              for k in sorted({c.records[i][0] for i in raw})}
    elif arm == "scoped":
        ids = bound
    elif arm == "gap":
        if c.trust == "verified":
            ids = bound[:1]
        if c.trust != "verified":
            hints["scope"] = "Target not verified. Check target before relying on records."
        if not raw:
            hints["coverage"] = "No hits; a lookup cannot expand this search."
        elif pool["truncated"]:
            hints["coverage"] = "Recall window exhausted. Evidence may be incomplete."
        elif not ids:
            hints["coverage"] = "No bound value supplied. Search hits are available."
        elif any(i not in ids and c.records[i][0] == c.binding for i in raw):
            hints["coverage"] = "More hits for this subject; verify before answering."
    return ids, hints


def offline():
    rows = []
    with tempfile.TemporaryDirectory() as d:
        for c in CASES:
            pool = retrieve(c, Path(d) / (c.name + ".db"))
            for arm in ARMS:
                ids, hints = prepare(c, pool, arm)
                need = set(c.required)
                text = json.dumps([material(c, ids), hints], ensure_ascii=False)
                assert "REVOKED_CANARY" not in text
                rows.append(dict(name=c.name, arm=arm, **pool, initial=ids, hints=hints,
                                 required=list(c.required), missing=sorted(need-set(ids)),
                                 extra=len(set(ids)-need), characters=len(text)-8,
                                 wrong_subject=sum(c.records[i][0] not in {c.records[j][0] for j in need}
                                                   for i in ids) if need else 0,
                                 raw_gap=sorted(need-set(pool["raw"])),
                                 picked_gap=sorted(need-set(pool["picked"]))))
    return rows


def report(rows):
    for arm in ARMS:
        g = [r for r in rows if r["arm"] == arm]
        print(arm, "complete", sum(not r["missing"] for r in g),
              "extra/wrong/chars", *(sum(r[k] for r in g)
                                     for k in ("extra", "wrong_subject", "characters")),
              "unreachable", [r["name"] for r in g if r["raw_gap"]],
              "selected gap", [r["name"] for r in g if r["picked_gap"]])


if __name__ == "__main__":
    rows = offline()
    report(rows)
    if len(sys.argv) == 2:
        with Path(sys.argv[1]).open("x", encoding="utf8") as out:
            json.dump(rows, out, ensure_ascii=False, indent=1)
