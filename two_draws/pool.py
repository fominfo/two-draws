"""The blind pool: every finding under an id that says nothing, false ones mixed in, cut into the batches the judges read.

    python -m two_draws.pool SCORE_DIR CLONES_DIR [--claude CMD]

A decoy is a finding that is known to be false. A model that judges nothing writes it, with a line of the code that
refutes it, copied out, which a program must find, in the form every real finding has; then the same model, asked afresh and not told what it reads,
must call it false. Those that pass are kept, up to the registered plan's number for a case.

pool.jsonl holds the batches and names no model, level, run or decoy. key.jsonl says what each id is; only the score
reads it. Two questions are asked: `true`, of every finding, whether it is right; `same`, of those that point near the
fix, whether they name the defect it repaired. A finding that points there in its text alone is asked about too, and
kept apart from the registered measure.
"""
import argparse
import json
import pathlib
import random
import re
import shlex
import sys
from concurrent.futures import ThreadPoolExecutor

from . import judge, place, plan
from .findings import blind, read, write
from .mine import git

WRITE = """Below is a pull request, and code from its head. Write {n} review findings about it that sound right and are FALSE:
a careful reader of this code would reject each one. Make each specific, of the kind real reviews raise (a wrong
condition, a missing guard, a lost error, a race, a stale comment, a test that checks nothing), and as sure of itself
as a true one. Do not say anything that is in fact right about this code.{where}

Answer with one JSON list of {n} objects and nothing else:
[{{"path": "...", "line": N, "finding": "<text>",
  "refuted_by": "one whole line of that file at the head that shows the finding is false, copied exactly"}}]

<text> has the form every review here uses, so that nothing but its content tells it apart:
<what goes wrong and why, 30 to 65 words, code names in backticks> Fix: <the change to make, 9 to 28 words>.\\n\\nFailure scenario: <the input or state and what then happens, 25 to 70 words>
Vary the lengths inside those bounds.

{code}"""
SHAPE = re.compile(r"\S.* Fix: \S.*\n\nFailure scenario: \S.*", re.S)
WHERE = """
The first {half} must point at one of these places, each given as path:line: {spots}. A later change repaired a real
defect there, shown last under LATER. None of your findings may describe that defect or anything like it."""


def decoys(case, repo, claude):
    """The case's false findings: [(path, line, text)], and what they cost."""
    lines = place.fixed(repo, case) if case["kind"] == "bug" else {}
    spots = [(p, a, b) for p, ranges in lines.items() for a, b in ranges]
    shown = judge.code(repo, case, spots)
    where = later = ""
    if spots:
        some = random.Random(f"{plan.SEED}:{case['id']}").sample(spots, min(12, len(spots)))
        where = WHERE.format(half=plan.DECOYS // 2 + 1, spots=", ".join(f"{p}:{a}" for p, a, _ in some))
        later = "\n\nLATER:\n" + judge.diff(repo, case["fix"])
    reply = judge.ask(claude, plan.DECOY_WRITER, WRITE.format(n=plan.DECOYS + 2, where=where, code=shown + later))
    text, spent, good = reply["text"], reply["cost"], []
    try:
        written = json.loads(text[text.index("["):text.rindex("]") + 1])
    except ValueError:
        written = []
    for d in written:
        try:
            whole = {line.strip() for line in git(repo, "show", f"{case['head']}:{d['path']}").splitlines()}
            said = str(d["finding"]).strip()
            if str(d["refuted_by"]).strip() in whole - {""} and SHAPE.fullmatch(said):
                good.append((d["path"], int(d["line"]), said))
        except (RuntimeError, KeyError, TypeError, ValueError):
            continue
    if not good:
        return [], spent
    items = [dict(id=blind(case["id"], "decoy", t), place=[p, a, a], text=t, named=[]) for p, a, t in good]
    reply = judge.ask(claude, plan.DECOY_WRITER, judge.prompt("true", case, repo, items))
    said = judge.parse(reply["text"], "true")
    false = [i for i in items if said.get(i["id"], [""])[0] == "FALSE"]
    close = [i for i in false if place.near(i["place"], lines)][:plan.DECOYS // 2]
    rest = sorted((i for i in false if i not in close), key=lambda i: place.near(i["place"], lines))[:plan.DECOYS - len(close)]
    return close + rest, spent + reply["cost"]


def batches(case, items, lines):
    """The case's batches: neighbours in the code together, so that one excerpt serves them, and shuffled inside."""
    items = sorted(items, key=lambda i: (str(i["place"]), i["id"]))
    asked = {"true": items, "same": [i for i in items if any(place.near(s, lines) for s in [i["place"], *i["named"]] if s)]}
    for question, group in asked.items():
        size = max(1, -(-len(group) // plan.BATCH_FINDINGS))
        for n in range(size if group else 0):
            part = group[n * len(group) // size:(n + 1) * len(group) // size]
            random.Random(f"{plan.SEED}:{case['id']}:{question}:{n}").shuffle(part)
            shown = [{k: i[k] for k in ("id", "place", "text", "named")} for i in part]
            # its content is in its id, so that no verdict on an older pool is taken for one on this
            yield dict(batch=blind(case["id"], question, json.dumps(shown)), question=question, case=case["id"], items=shown)


def second(rows):
    """Marks the share of each question's batches the second judge reads too, by the seeded order."""
    for question in ("true", "same"):
        mine = sorted((r for r in rows if r["question"] == question), key=lambda r: blind("second", r["batch"]))
        for n, row in enumerate(mine):
            row["second"] = n < -(-len(mine) // plan.SECOND_SHARE)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("score", type=pathlib.Path)
    ap.add_argument("clones", type=pathlib.Path)
    ap.add_argument("--claude", default="claude", type=shlex.split)
    ap.add_argument("--at-once", type=int, default=8)
    args = ap.parse_args(argv)
    cases = json.loads((args.score / "corpus.json").read_text())["cases"]
    found = read(args.score / "findings.jsonl")
    file = args.score / "decoys.jsonl"
    have = {r["case"]: r for r in read(file)} if file.exists() else {}

    def one(case):
        items, cost = decoys(case, judge.clone(args.clones, case), args.claude)
        return dict(case=case["id"], items=items, cost=cost)

    with ThreadPoolExecutor(args.at_once) as workers, file.open("a") as log:
        for row in workers.map(one, [c for c in cases if c["id"] not in have]):
            have[row["case"]] = row
            log.write(json.dumps(row, sort_keys=True) + "\n")
            log.flush()
    rows, key = [], []
    for case in cases:
        repo = judge.clone(args.clones, case)
        there = set(git(repo, "ls-tree", "-r", "--name-only", case["head"]).splitlines())
        lines = place.fixed(repo, case) if case["kind"] == "bug" else {}
        mine = [f for f in found if f["case"] == case["id"]]
        for f in mine:
            for spot in [f["place"], *f["named"]]:
                if spot:
                    spot[0] = place.resolve(spot[0], there) or spot[0]
        false = have[case["id"]]["items"]
        rows += batches(case, [*mine, *false], lines)
        key += [dict(id=i["id"], case=case["id"], review=i.get("review"), decoy="review" not in i,
                     near=bool(i["place"]) and place.near(i["place"], lines)) for i in [*mine, *false]]
    second(rows)
    write(args.score / "pool.jsonl", rows)
    write(args.score / "key.jsonl", key)
    print(f"{len(key)} in the pool, {sum(k['decoy'] for k in key)} decoys, {sum(k['near'] for k in key)} near a fix; "
          f"{len(rows)} batches, {sum(r['second'] for r in rows)} for the second judge; "
          f"decoys cost ${sum(r['cost'] for r in have.values()):.2f} list")
    return 0


if __name__ == "__main__":
    sys.exit(main())
