"""Check relative markdown links under docs/ (and repo root) resolve to files.

Usage: python scripts/_check_doc_links.py [ROOT] [--verbose]
"""
import re
import sys
from pathlib import Path

LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
SKIP_DIRS = {"__pycache__", ".git", "session.db"}


def main():
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") \
        else Path(__file__).resolve().parents[1]
    verbose = "--verbose" in sys.argv
    md_files = [p for p in (root / "docs").rglob("*.md") if not SKIP_DIRS & set(p.parts)]
    md_files += [root / "README.md", root / "README_CN.md"]
    bad = 0
    total = 0
    for f in md_files:
        text = f.read_text(encoding="utf-8", errors="replace")
        # strip fenced code blocks
        text = re.sub(r"```.*?```", "", text, flags=re.S)
        for m in LINK.finditer(text):
            target = m.group(1)
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0]
            if not path_part:
                continue
            total += 1
            dest = (f.parent / path_part).resolve()
            if not dest.exists():
                bad += 1
                print(f"BROKEN {f.relative_to(root).as_posix()} -> {target}")
    print(f"checked {total} relative links in {len(md_files)} files, broken: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
