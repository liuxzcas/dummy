"""One-off: regroup docs/08-runtime into subfolders and rewrite links.

Run from repo root:  python scripts/_reorg_08_runtime.py [--apply] [--root DIR]
Without --apply it only prints the planned moves/edits.
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# name (relative to docs/08-runtime, posix) -> new path relative to docs/08-runtime
# empty prefix = stays where it is
MOVES = {}
for n in ("R0.1-inventory.md", "R0.2-scenarios.md", "R0.3-lifecycle.md",
          "R0.4-acceptance.md", "R0.5-interaction.md",
          "R1-control-experiment.md", "R1-observations.csv",
          "R2.1-runtime-architecture.md", "R2.2-migration.md"):
    MOVES[n] = f"design/{n}"
for n in ("R2.3-findings.md", "R2.3-protocol.md", "R2.3-live-report.md",
          "R2.3-offline.json", "R2.3-stress.json", "R2.3-live.json",
          "R2.3-diagnostic.json", "R2.3-store.json"):
    MOVES[n] = f"research/r2.3/{n}"
for n in ("R2.4-findings.md", "R2.4-protocol.md", "R2.4-results.json", "R2.4-scoped.json"):
    MOVES[n] = f"research/r2.4/{n}"
for n in ("R2.5-findings.md", "R2.5-protocol.md", "R2.5-live.json",
          "R2.5-diagnostic.json", "R2.5-final-pools.json"):
    MOVES[n] = f"research/r2.5/{n}"
for n in ("R2.6-architecture.md", "R2.6-contracts.md", "R2.6-replay.md", "R2.6-replay.json"):
    MOVES[n] = f"research/r2.6/{n}"
for i in "1234":
    for n in (f"P4.{i}-findings.md", f"P4.{i}-protocol.md", f"P4.{i}-live.jsonl"):
        MOVES[n] = f"research/p4.{i}/{n}"
MOVES["P4.1-live-findings.md"] = "research/p4.1/P4.1-live-findings.md"
MOVES["P4.2-live-findings.md"] = "research/p4.2/P4.2-live-findings.md"
for n in ("P4.4-offline.md",):
    MOVES[n] = f"research/p4.4/{n}"
for n in ("P5-findings.md", "P5-protocol.md", "P5-live.json",
          "P5-diagnostic.json", "P5-replay.json"):
    MOVES[n] = f"research/p5/{n}"
for n in ("M6-route-review-20261220.md", "M6.0-acceptance.md",
          "M6.1-shared-writes.md", "M6.2-goals.md"):
    MOVES[n] = f"delivery/m6/{n}"
for n in ("continuity-acceptance-20261220.md", "M6.3-switching.md", "M6.4-recovery.md"):
    MOVES[n] = f"acceptance/{n}"

DELETES = ["HANDOFF-2026-12-19.md", "HANDOFF-2026-12-20.md"]

MD_LINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")


def rel_join(base: Path, target: str, root: Path) -> str:
    """Resolve target (posix-style, relative to base) against root.

    Links may climb above root (e.g. a docs file linking to ../../x.py that is
    missing before the move). Returning None for those lets the caller leave the
    link alone.
    """
    joined = os.path.normpath((base / target).as_posix()).replace("\\", "/")
    if joined == ".." or joined.startswith("../"):
        return None
    return joined


def main():
    root = ROOT
    for i, a in enumerate(sys.argv):
        if a == "--root":
            root = Path(sys.argv[i + 1]).resolve()
    apply = "--apply" in sys.argv
    d8 = root / "docs" / "08-runtime"

    # full-map: docs/08-runtime/<rel> -> docs/08-runtime/<new rel>
    full = {f"docs/08-runtime/{old}": f"docs/08-runtime/{new}" for old, new in MOVES.items()}
    for old in MOVES:
        if not (d8 / old).exists():
            print(f"MISSING {old}")

    def map_path(root_rel: str) -> str:
        return full.get(root_rel, root_rel)

    # ---------- planned edits ----------
    edits = {}

    md_files = [p for p in d8.rglob("*.md") if "__pycache__" not in p.parts]
    md_files += [p for p in (root / "docs").rglob("*.md")
                 if p != d8 and d8 not in p.parents]
    md_files += [root / "README.md", root / "README_CN.md"]
    py_files = [p for p in (root / "scripts").glob("*.py") if p.name != "_reorg_08_runtime.py"]
    py_files += list((root / "tests").rglob("*.py"))
    md_files += list((root / "tests").rglob("*.md"))

    for f in md_files:
        if not f.exists():
            continue
        old_rel = f.relative_to(root).as_posix()
        if old_rel.startswith("docs/08-runtime/") and "/" not in old_rel[len("docs/08-runtime/"):]:
            new_rel = map_path(old_rel)
        else:
            new_rel = old_rel
        src = open(f, encoding="utf-8", newline="").read()
        old_dir = Path(old_rel).parent
        new_dir = Path(new_rel).parent

        def fix(m):
            label, target = m.group(1), m.group(2)
            if target.startswith(("http://", "https://", "mailto:", "#")):
                return m.group(0)
            anchor = ""
            if "#" in target:
                target, anchor = target.split("#", 1)
                anchor = "#" + anchor
            if not target or target.startswith("/"):
                return m.group(0)
            t_old = rel_join(old_dir, target, root)
            if t_old is None:
                return m.group(0)
            t_new = map_path(t_old)
            new_link = os.path.relpath(root / t_new, root / new_dir).replace("\\", "/")
            # files that stay put and link to files that stay put: keep the
            # original text (minimal diff). Files that move re-express every
            # relative link against their new depth.
            if t_new == t_old and new_rel == old_rel:
                return m.group(0)
            if new_link == target:
                return m.group(0)
            return f"[{label}]({new_link}{anchor})"

        out = MD_LINK.sub(fix, src)

        # links to the handoff files: keep the label, drop the link
        out = re.sub(r"\[([^\]]*)\]\((?:\.\./)*HANDOFF-2026-12-(?:19|20)\.md\)", r"\1", out)
        out = re.sub(r"docs/08-runtime/HANDOFF-2026-12-(?:19|20)\.md",
                     "docs/00-overview/roadmap.md", out)
        if out != src:
            edits[f] = out

    flat = re.compile(r"docs/08-runtime/([A-Za-z0-9._-]+\.(?:md|json|jsonl|csv|py))")
    for f in py_files:
        src = open(f, encoding="utf-8", newline="").read()
        out = flat.sub(lambda m: "docs/08-runtime/" + full.get(
            "docs/08-runtime/" + m.group(1), "docs/08-runtime/" + m.group(1)
        )[len("docs/08-runtime/"):], src)
        if out != src:
            edits[f] = out

    for p in sorted(edits):
        print(f"EDIT {p.relative_to(root).as_posix()}")
    if not apply:
        return
    for p, out in edits.items():
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(out)
    for old, new in MOVES.items():
        dst = d8 / new
        dst.parent.mkdir(parents=True, exist_ok=True)
        (d8 / old).rename(dst)
    for n in DELETES:
        p = d8 / n
        if p.exists():
            p.unlink()
    print(f"applied: {len(MOVES)} moved, {len(DELETES)} deleted, {len(edits)} files edited")


if __name__ == "__main__":
    main()
