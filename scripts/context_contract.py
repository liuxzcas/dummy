"""Offline R2.6 contract examples. No routing by user text or model calls."""
from dataclasses import dataclass, asdict
from pathlib import Path
import json


@dataclass(frozen=True)
class Request:
    # Inputs here are already authorized. One object/property/version per group.
    subjects: tuple
    raw: tuple
    selected: tuple
    binding: str = ""
    basis: str = "none"
    explicit: str = ""
    many: bool = False
    exception: bool = False
    truncated: bool = False
    source_ok: bool = True
    revision_current: bool = True
    access: bool = True


@dataclass(frozen=True)
class Delivery:
    status: str
    offer: tuple = ()
    next_step: str = "none"


def decide(q):
    if not q.access:
        return Delivery("unavailable")
    if not q.revision_current:
        return Delivery("stale", next_step="refresh")
    if q.exception:
        return Delivery("use_current_instruction")
    subject = q.explicit or (q.binding if q.basis == "verified" else "")
    if not subject:
        return Delivery("scope_unresolved", next_step="clarify")
    if not q.source_ok:
        return Delivery("source_error", next_step="retry_read")
    if q.truncated:
        return Delivery("window_incomplete", next_step="widen")
    hits = tuple(i for i in q.raw if q.subjects[i] == subject)
    if not hits:
        return Delivery("no_match", next_step="reformulate")
    if len(hits) > 1 and not q.many:
        return Delivery("review_group", next_step="compare")
    if not set(hits).issubset(q.selected):
        return Delivery("partial_group", next_step="expand")
    return Delivery("available", hits)


def replay():
    from context_delivery import CASES
    directory = Path(__file__).resolve().parents[1] / "docs/08-runtime/research/r2.5"
    pools = json.loads((directory / "R2.5-final-pools.json").read_text(encoding="utf8"))
    rows = {r["name"]: r for r in pools if r["arm"] == "gap"}
    # Additional manually annotated task signals; not predictions or answer values.
    explicit = {"owner": "me", "switch": "client", "stale": "me", "misbound": "me",
                "middle": "B", "last": "B", "revoked": "me", "language": "me"}
    for case in CASES:
        pool = rows[case.name]
        for mode in ("binding", "with_task_signal"):
            enriched = mode == "with_task_signal"
            q = Request(subjects=tuple(r[0] for r in case.records),
                        raw=tuple(pool["raw"]), selected=tuple(pool["picked"]),
                        binding=case.binding, basis=case.trust, truncated=pool["truncated"],
                        explicit=explicit.get(case.name, "") if enriched else "",
                        many=enriched and case.name == "multiple",
                        exception=enriched and case.name == "exception")
            choice = decide(q)
            yield dict(case=case.name, mode=mode, **asdict(choice))


if __name__ == "__main__":
    print(json.dumps(list(replay()), indent=1))
