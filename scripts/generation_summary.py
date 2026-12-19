import csv
from pathlib import Path
import sys
from scripts.generation_replay import read


def summarize(root):
    data = {
        s: {a["id"]: a["scores"] for a in read(root / s / "answers.jsonl")}
        for s in "ACD"
    }
    common = set.intersection(*(set(d) for d in data.values()))
    for budget in (2048, 4096):
        keys = sorted(k for k in common if k.endswith("-" + str(budget)))
        if not keys:
            continue
        for s, d in data.items():
            totals = {m: sum(d[k][m] for k in keys) for m in d[keys[0]]}
            logs = [
                r
                for r in read(root / s / "usage.jsonl")
                if "usage" in r and r["run"][1:] in keys
            ]
            diff = [d[k]["strict"] - data["A"][k]["strict"] for k in keys]
            yield dict(
                strategy=s,
                budget=budget,
                n=len(keys),
                **totals,
                wins_vs_A=diff.count(1),
                losses_vs_A=diff.count(-1),
                input_tokens=sum(r["input_tokens"] for r in logs),
                output_tokens=sum(r["output_tokens"] for r in logs),
                cached=sum(r["usage"].get("prompt_cache_hit_tokens", 0) for r in logs),
                seconds=round(sum(r["seconds"] for r in logs), 2),
                peak_cny=sum(r["micro"] for r in logs) / 1e6,
            )


if __name__ == "__main__":
    rows = list(summarize(Path(sys.argv[1])))
    if not rows:
        raise SystemExit("No paired results")
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
