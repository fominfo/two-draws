"""Freeze the corpus: the confirmed bug cases and the clean ones, in the seeded order.

    python -m two_draws.corpus candidates.jsonl verdicts.jsonl --out corpus.json
"""
import argparse
import json
import pathlib
import sys
from collections import Counter

from . import plan
from .mine import rank


def take(cases, limit):
    """The first LIMIT cases of the seeded order, at most PER_REPO from one project."""
    out, per = [], Counter()
    for case in sorted(cases, key=rank):
        if len(out) < limit and per[case["repo"]] < plan.PER_REPO:
            out.append(case)
            per[case["repo"]] += 1
    return out


def freeze(candidates, verdicts):
    yes = {v["id"] for v in verdicts if v["confirmed"]}
    bug = take([c for c in candidates if c["kind"] == "bug" and c["id"] in yes], plan.BUG_CASES)
    buggy = {c["id"] for c in candidates if c["kind"] == "bug"}
    clean = take([c for c in candidates if c["kind"] == "clean" and c["id"] not in buggy], plan.CLEAN_CASES)
    return dict(seed=plan.SEED, window_start=plan.WINDOW_START, bug=len(bug), clean=len(clean),
                label="full" if len(bug) >= plan.BUG_FLOOR else "pilot", cases=sorted(bug + clean, key=rank))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("candidates")
    ap.add_argument("verdicts")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    rows = [[json.loads(line) for line in pathlib.Path(p).read_text().splitlines()]
            for p in (args.candidates, args.verdicts)]
    corpus = freeze(*rows)
    pathlib.Path(args.out).write_text(json.dumps(corpus, indent=1, sort_keys=True) + "\n")
    print(f"{corpus['label']}: {corpus['bug']} bug cases, {corpus['clean']} clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
