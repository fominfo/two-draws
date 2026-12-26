"""The reviews and their findings as rows, read from a finished run that is left as it is; the void gate comes first.

    python -m two_draws.findings RUN_DIR TASKS_DIR corpus.json SCORE_DIR

Every trial is judged void or valid once more from its own stream, and must agree with the row the run wrote. Then
SCORE_DIR gets corpus.json, reviews.jsonl (a row a valid review) and findings.jsonl (a row a finding, with its place
and its text, the numbering and the labels taken off). Exit 3 when the gate does not pass: then nothing is written.
"""
import argparse
import hashlib
import json
import pathlib
import re
import sys
from collections import Counter

from . import plan, void

ITEM = re.compile(r"(\d+)\. (.*)")
LABELS = re.compile(r"(?:(?:Security|Pre-existing|Nit)(?: · | ))+")
PLACE = re.compile(r"`([^`]+?)(?::(\d+)(?:-(\d+))?)?`:?\s*")
NAMED = re.compile(r"([\w@$()\[\]+~./-]+\.\w+):(\d+)(?:-(\d+))?")
COUNT = re.compile(r"(?m)^(\d+) findings?\b.*:$")


def place(path, low, high):
    path = path.removeprefix("/app/").removeprefix("./")
    return [path, int(low), max(int(low), int(high or low))] if low else [path, None, None]


def parse(answer):
    """The findings of one review's answer. Raises where the list does not read as the command writes it."""
    items = []
    for line in answer.split("\n"):
        if (start := ITEM.fullmatch(line)) and int(start[1]) == len(items) + 1:
            items.append([start[2]])
        elif items and (not line.strip() or line.startswith("   ")):
            items[-1].append(line.strip())
        elif items:
            break                      # a remark after the list is no part of its last finding
    said = COUNT.findall(answer)
    if [str(len(items))] != said and not (not items and not said and "no issues" in answer):
        raise ValueError(f"{len(items)} findings read where the answer says {', '.join(said) or 'nothing'}")
    out = []
    for lines in items:
        text = LABELS.sub("", "\n".join(lines).strip(), count=1) if LABELS.match(lines[0]) else "\n".join(lines).strip()
        head = PLACE.match(text)
        body = text[head.end():] if head else text
        out.append(dict(place=place(*head.groups()) if head else None, text=body,
                        named=[place(*m) for m in NAMED.findall(body)]))
    return out


def gate(recorded, again, cases):
    """What keeps the run from being scored: [] is a pass."""
    why = []
    key = lambda r: (r["task"], r["trial"])
    if {key(r): r["void"] for r in recorded} != {key(r): r["void"] for r in again}:
        why.append("the streams do not bear out the rows the run wrote")
    voided = sum(1 for r in again if r["void"])
    if voided * 10 >= len(again):
        why.append(f"{voided} of {len(again)} reviews are void")
    count = Counter((r["task"], r["model"], r["level"]) for r in again if not r["void"])
    if odd := [k for k, n in count.items() if n > plan.RUNS or k[1:] not in plan.ARMS or k[0] not in cases]:
        why.append(f"{len(odd)} cells of the grid hold what was not registered, first {odd[0]}")
    return why


def answer(trial):
    return str(next(e for e in reversed(void.events(trial / "agent" / "claude-code.txt")) if e.get("type") == "result")["result"])


def blind(*parts):
    """An id that says nothing about what it names."""
    return "f" + hashlib.sha256(":".join([plan.SEED, *map(str, parts)]).encode()).hexdigest()[:9]


def write(path, rows):
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))


def read(path):
    return [json.loads(line) for line in pathlib.Path(path).read_text().splitlines()]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    for name in ("run", "tasks", "corpus", "out"):
        ap.add_argument(name, type=pathlib.Path)
    args = ap.parse_args(argv)
    case_of = {r["task"]: r["case"] for r in json.loads((args.tasks / "manifest.json").read_text())}
    recorded = [r for path in sorted((args.run / "reviews").glob("*.jsonl")) for r in read(path)]
    jobs = {(row["task"], row["trial"]): (folder, row) for folder in sorted((args.run / "jobs").iterdir())
            for row in void.reviews(folder)}
    again = [row for _, row in jobs.values()]
    why = gate(recorded, again, case_of)
    print(f"void gate: {len(again)} reviews, {sum(1 for r in again if r['void'])} void; " + ("; ".join(why) or "passed"))
    if why:
        return 3
    reviews, found, seen = [], [], Counter()
    for (task, trial), (folder, row) in sorted(jobs.items()):
        if row["void"]:
            continue
        items = parse(answer(folder / trial))
        arm = (row["model"], row["level"])
        seen[task, arm] += 1
        name = blind(trial)
        reviews.append(dict(review=name, case=case_of[task], model=arm[0], level=arm[1], run=seen[task, arm],
                            cost=row["cost"], minutes=row["minutes"], findings=len(items)))
        found += [dict(item, id=blind(trial, n), review=name, case=case_of[task]) for n, item in enumerate(items, 1)]
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "corpus.json").write_text(args.corpus.read_text())
    write(args.out / "reviews.jsonl", reviews)
    write(args.out / "findings.jsonl", found)
    print(f"{len(reviews)} reviews, {len(found)} findings, {sum(1 for f in found if not (f['place'] or [0, 0])[1])} with no line")
    return 0


if __name__ == "__main__":
    sys.exit(main())
