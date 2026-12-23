"""R2.5 paired follow-up, at most 32 calls across six selected cases."""
from dataclasses import replace
from context_delivery_live import CASES, DIR, run_one
import argparse
import json
import os
import random


def pairs():
    rows = json.loads((DIR/"R2.5-final-pools.json").read_text(encoding="utf8"))
    trials = []
    for r in rows:
        c = next(c for c in CASES if c.name == r["name"])
        if c.name in ("stale", "misbound") and r["arm"] in ("pull", "auto", "catalog", "gap"):
            trials.append((c, r, "hide-binding", dict(binding="", trust="none")))
        if c.name in ("window", "language", "budget", "conflict") and r["arm"] == "gap":
            trials.append((c, dict(r, initial=[]), "hide-value", {}))
            trials.append((c, dict(r, hints={"coverage":
                "Evidence may be incomplete. If required facts cannot be verified, answer UNKNOWN."}),
                           "generic-warning", {}))
    assert len(trials) == 16
    random.Random(12026).shuffle(trials)
    return trials


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="at most 32 paid requests")
    args = parser.parse_args()
    path = DIR/"R2.5-diagnostic.json"
    if args.live:
        from context_delivery_live import ROOT
        from dotenv import load_dotenv
        from openai import OpenAI
        load_dotenv(ROOT/".env")
        client = OpenAI(api_key=os.environ["DUMMY_API"], base_url="https://api.deepseek.com",
                        max_retries=0, timeout=35)
        with path.open("x", encoding="utf8") as fp:
            data = []
            for c, row, label, changes in pairs():
                result = run_one(client, row, sample=replace(c, **changes))
                data.append(dict(result, diagnostic=label, initial=row["initial"]))
            json.dump(data, fp, ensure_ascii=False, indent=1)
    data = json.loads(path.read_text(encoding="utf8"))
    for r in data:
        print(r["name"], r["arm"], r["diagnostic"], r["asked"], r.get("answer",r.get("error")))
    print(sum(r["attempts"] for r in data), sum(r["tokens"] for r in data))
