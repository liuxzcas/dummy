"""Real SQLite retrieval with a temporary corpus. No model or production DB."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from context_study import needs
from memory_subsystem import MemorySubsystem, MemoryQuery
from session_store import SessionStore


def probe():
    with TemporaryDirectory() as tmp:
        s = SessionStore(str(Path(tmp) / "context.db"))
        sid = s.create_session()
        facts = [
            ("用户的报表默认语言是 Spanish", "active"),
            ("用户的报表默认语言是 French", "historical"),
            ("客户乙的报表默认语言是 German", "active"),
            ("用户不接受周末安排会议", "active"),
            ("用户的时区是 UTC+3", "active"),
            ("用户的时区是 UTC+9", "active"),
        ]
        ids = [s.add_memory(sid, fact, source="user_said", state="confirmed", lifecycle=life)
               for fact, life in facts]
        ms = MemorySubsystem(s)
        result = []
        for q, expected in [
            ("报表默认语言", [0]),
            ("我通常用哪门语言写报表？", [0]),
            ("What is my preferred language for reports?", [0]),
            ("会议能安排在周末吗？", [3]),
            ("我的时区", [4, 5]),
            ("这次改用 German，以后保持原设置", []),
            ("解释一下时区的概念", []),
        ]:
            raw = [ids.index(r["seq"]) for r in s.search(q, source="memory", limit=10)]
            selection = ms.retrieve(MemoryQuery(q, include_history=False))["sel"]
            selected = [ids.index(x.id) for x in selection.picked]
            dropped = [(ids.index(x.id), reason) for x, reason in selection.dropped]
            assert 1 not in selected, "historical leaked"
            result.append(dict(query=q, expected=expected, raw=raw, dropped=dropped, forced=selected,
                               routed=selected if needs(q).memory else []))
        return dict(facts=facts, results=result)


if __name__ == "__main__":
    print(json.dumps(probe(), indent=2))
