"""Post-baseline checks for source budgets, bindings and selection failures."""
import json
from context_study import CASES, visible, supply, missing


def select(c, strategy):
    if strategy == "no_background":
        return supply(dict(c, background=""), "D"), []
    if strategy == "reversed":
        return supply(dict(c, records=c["records"][::-1]), "D"), []
    if strategy == "alternate_binding":
        return supply(c if c["id"] % 2 else dict(c, bound=""), "E"), []
    if strategy == "catalog":
        return [], sorted({(r["source"], r["scope"]) for r in visible(c)})
    if strategy == "unbound":
        return supply(dict(c, bound=""), "E"), []
    if strategy == "E":
        return supply(c, "E"), []
    if strategy == "all":
        return visible(c), []
    left = dict(c, records=list(c["records"]))
    chosen = []
    for _ in range(int(strategy[-1])):
        # Use identical ranking; stable ties allow an input-order sensitivity check.
        best = supply(left, "D")
        if not best:
            break
        chosen.extend(best)
        left["records"].remove(best[0])
    return chosen, []


def evaluate(c, strategy):
    rows, catalog = select(c, strategy)
    gap = missing(c, rows)
    assert all(r["scope"] != "revoked" for r in rows)
    return {"id": c["id"], "strategy": strategy, "complete": not gap,
            "gaps": gap, "unneeded": sum(r["source"] not in c["required"] for r in rows),
            "catalog_entries": len(catalog),
            "characters": sum(len(r["text"]) for r in rows)}


def main():
    rows = [evaluate(c, s) for s in ("top1", "top2", "E", "catalog", "unbound", "all",
                                     "no_background", "reversed", "alternate_binding")
            for c in CASES]
    print(json.dumps(rows, ensure_ascii=True, indent=1))


if __name__ == "__main__":
    main()
