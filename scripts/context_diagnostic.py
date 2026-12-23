"""Exploratory paired diagnostic. Default validates the stored results without API calls."""
import argparse
import json
import os
import random
from context_study import CASES, ROOT, payload, visible

folder = ROOT / "docs/08-runtime/research/r2.3"
out = folder / "R2.3-diagnostic.json"
tasks = [(c, kind) for c in CASES if not c["required"] for kind in ("none", "all")]
random.Random(12020).shuffle(tasks)


def run():
    from openai import OpenAI
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    client = OpenAI(api_key=os.environ["DUMMY_API"], base_url="https://api.deepseek.com",
                    timeout=35, max_retries=0)
    results = []
    for c, kind in tasks:
        msgs = payload(c, "C")
        if kind == "all":
            content = json.loads(msgs[-1]["content"])
            content["supplied"] = visible(c)
            msgs[-1]["content"] = json.dumps(content, ensure_ascii=False)
        assert "REVOKED_CANARY" not in json.dumps(msgs)
        row = dict(id=c["id"], condition=kind)
        try:
            result = client.chat.completions.create(
                model="deepseek-v4-flash", messages=msgs, temperature=0, max_tokens=256,
                extra_body={"thinking": {"type": "disabled"}})
            row.update(model=result.model, tokens=result.usage.total_tokens,
                       answer=result.choices[0].message.content.strip())
        except Exception as exc:
            row["error"] = type(exc).__name__
        results.append(row)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="12 paid requests; new output only")
    if parser.parse_args().live:
        with out.open("x", encoding="utf8") as f:
            json.dump(run(), f, ensure_ascii=False, indent=2)
    rows = json.loads(out.read_text(encoding="utf8"))
    assert sorted((r["id"], r["condition"]) for r in rows) == sorted((c["id"], k) for c,k in tasks)
    for row in sorted(rows, key=lambda r:r["id"]):
        print(row)
