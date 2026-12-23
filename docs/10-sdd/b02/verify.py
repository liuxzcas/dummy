"""Check the B02 evidence snapshot offline, without importing the runtime."""
import csv
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def check(ok, message):
    if not ok:
        raise SystemExit(message)


def main():
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    cases = (HERE / "cases.csv").read_bytes().replace(b"\r\n", b"\n")
    check(hashlib.sha256(cases).hexdigest() == manifest["cases_sha256"], "cases.csv changed")
    rows = list(csv.DictReader(cases.decode().splitlines()))
    check(len(rows) == len({r["test"] for r in rows}) == 667, "unexpected case set")
    for run, files, count, failures in (
        ("baseline", manifest["files"][:-1], 663, 2),
        ("affected-1", manifest["affected-1"], 141, 0),
    ):
        selected = [r for r in rows if r[run]]
        # JUnit classname is tests.module or tests.module.TestClass.
        modules = {"/".join(r["test"].split("::")[0].split(".")[:2]) + ".py"
                   for r in selected}
        check(modules == set(files) and len(selected) == count, run + " coverage")
        check(sum(r[run] == "failed" for r in selected) == failures and
              all(r[run] in ("passed", "failed") for r in selected), run + " outcomes")
    check(all((r["affected-1"] or r["baseline"]) == "passed" for r in rows), "unresolved case")
    print("663 baseline (2 failed), 141 affected (0 failed), 667 merged passed")
    hashes = manifest["sha256"]
    check(len(hashes) == 81 and set(manifest["files"]) <= hashes.keys(), "manifest coverage")
    for name, expected in hashes.items():
        path = (ROOT / name).resolve()
        check(path.is_relative_to(ROOT) and path.suffix in (".py", ".ini"), name)
        check(hashlib.sha256(path.read_bytes()).hexdigest() == expected, "changed: " + name)
    print("81 file hashes match")


if __name__ == "__main__":
    main()
