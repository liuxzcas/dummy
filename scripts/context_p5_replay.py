"""Replay only synthetic memory queries. Never contact a model or write production state."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from context_p5 import CASES, OUT, SessionStore
from memory_subsystem import MemorySubsystem
from text_tokenize import tokenize


def replay():
    data = json.loads(OUT.with_name("P5-diagnostic.json").read_text(encoding="utf8"))
    trials = []
    with TemporaryDirectory() as tmp:
        for c in CASES:
            if c.name not in {r["case"] for r in data}:
                continue
            store = SessionStore(str(Path(tmp) / (c.name + ".db")))
            sid = store.create_session()
            for value in c.values:
                store.add_memory(sid, value, state="confirmed", source="user_said")
            store.add_memory(sid, "REVOKED_CANARY", lifecycle="invalid")
            ms = MemorySubsystem(store)
            def read(q):
                status, items = ms.expand_current(q)
                body = [x.fact for x in items]
                assert "REVOKED_CANARY" not in body
                return dict(query=q, tokens=tokenize(q), status=status, records=body,
                            sufficient=all(any(v in t for t in body) for v in c.need))

            original = read(c.query)
            for r in data:
                if r["case"] != c.name:
                    continue
                queries = [read(a.get("query", c.query)) for a in r.get("args", [])
                           if a.get("source") == "memory"]
                trials.append(dict(case=c.name, arm=r["arm"], original=original, queries=queries,
                                   repaired=bool(queries and original["sufficient"] and
                                                 all(q["status"] == "no_match" for q in queries))))
    return trials


if __name__ == "__main__":
    print(json.dumps(replay(), indent=1))

