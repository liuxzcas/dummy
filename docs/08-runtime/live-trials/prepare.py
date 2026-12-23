"""Create a private trial copy. No network or credentials required."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
LIMITS = dict(A=32, B=32, C=48, D=40, E=36, F=40)


def prepare(suite, cap=None):
    limit = LIMITS[suite] if cap is None else cap
    if not 1 <= limit <= LIMITS[suite]:
        raise ValueError("Invalid request limit")
    folder = Path(tempfile.mkdtemp(prefix=f"Dummy-{suite}-"))
    (folder / "tools").mkdir()
    data = folder / "garage"
    data.mkdir()
    digest = hashlib.sha256()
    for src in sorted([*ROOT.glob("*.py"), *ROOT.glob("tools/*.py")]):
        name = src.relative_to(ROOT)
        shutil.copyfile(src, folder / name)
        digest.update(name.as_posix().encode() + b"\0" + (folder / name).read_bytes())
    shutil.copyfile(Path(__file__).with_name("trial_runner.py"), folder / "trial.py")
    files = {
        "A": {"schedule.txt": "Review meeting: Monday 10:00\n"},
        "B": {}, "C": {}, "D": {},
        "E": {"orders.csv": "id,region,status,amount\nO1,East,paid,120.50\nO2,West,void,999\nO3,East,refund,15.25\nO4,West,paid,40\nO4,West,paid,40\nO5,East,pending,70\n",
              "notes.txt": "Title: Orchid\nStatus: draft\nOwner: Lin\nStatus: draft\n"},
        "F": {"ledger.txt": "\n".join(f"Entry {i:04}: team-{i%17} reference R{i*37:06}" for i in range(1,401))}
    }
    for name, body in files[suite].items():
        (data / name).write_text(body, encoding="utf8")
    if suite == "E":
        skill = folder / "skills" / "receipt"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: receipt\ndescription: Format a fictional shipment receipt\n---\nUse exactly one line: SHIP | <id> | <city> | checked\n", encoding="utf8")
    config = dict(suite=suite, cap=limit, code=digest.hexdigest(), env=str(ROOT / ".env"))
    (folder / "trial.json").write_text(json.dumps(config), encoding="utf8")
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", choices=LIMITS)
    parser.add_argument("--cap", type=int)
    args = parser.parse_args()
    root = prepare(args.suite, args.cap)
    print(root, flush=True)
    subprocess.run([sys.executable, "-E", str(root / "trial.py"), "--check"], check=True)
