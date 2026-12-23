"""Offline only. Prepare one independent case, or check all cases in temporary copies."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import site
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BASE = HERE.parent / "b02" / "manifest.json"
GROUPS = ("stop", "add", "recover", "switch")
SPLITS = ("dev", "holdout")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check(ok, message):
    if not ok:
        raise ValueError(message)


def freeze():
    lock = json.loads((HERE / "freeze.json").read_bytes())
    for name, value in lock.items():
        check(digest((HERE / name).read_bytes().replace(b"\r\n", b"\n")) == value, name)
    return json.loads(BASE.read_bytes())["sha256"]


def verify_copy(work):
    for name, value in freeze().items():
        if not name.startswith("tests/") and name.endswith(".py"):
            check(digest((work / name).read_bytes()) == value, name)


def prepare(folder, split, group):
    hashes = freeze()
    cards = json.loads((HERE / (split + ".json")).read_bytes())
    check([c["group"] for c in cards] == list(GROUPS), "sample set")
    card = cards[GROUPS.index(group)]
    work = folder / "app"
    garage = work / "garage"
    folder.mkdir()
    garage.mkdir(parents=True)
    (work / ".b03").touch()
    (work / ".env").touch()
    for name, value in hashes.items():
        if name.startswith("tests/") or not name.endswith(".py"):
            continue
        data = (ROOT / name).read_bytes()
        check(digest(data) == value, name)
        path = work / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
    paths = {}
    check(set(card["initial"]) == set(card["expected"]) <= {"a", "b"}, "targets")
    for key, content in card["initial"].items():
        path = garage / (key + ".txt")
        path.write_text(content, encoding="utf-8")
        paths[key] = str(path)
    for field in ("goal", "next", "event"):
        card[field] = card[field].format(**paths)
    card["split"] = split
    card["freeze"] = digest((HERE / "freeze.json").read_bytes().replace(b"\r\n", b"\n"))
    dump(folder / "card.json", card)
    (work / "seed.py").write_bytes((HERE / "seed.py").read_bytes())
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC") if k in os.environ}
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.defpath
    env.update({k: str(folder) for k in ("HOME", "USERPROFILE", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA")})
    subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "seed.py", site.getusersitepackages()],
                   cwd=work, env=env, check=True, timeout=45)
    verify_copy(work)
    dump(folder / "result.json", dict(status="unrun", phase=None, evidence=[], failures=[],
         user_feedback=None, steps_to_recover=None, attribution=None, quality=None,
         supplement=None, recovery=None, execution=None, elapsed_ms=None, cost_usd=None))
    (folder / "events.jsonl").touch()
    return card


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("split", choices=SPLITS)
    parser.add_argument("group", choices=GROUPS)
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="dummy-b03-")) / (args.split + "-" + args.group)
    prepare(folder, args.split, args.group)
    print(folder)
