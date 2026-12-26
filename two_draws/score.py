"""The registered measures, from the judged pool. This is the one place where a verdict meets the arm it is about.

    python -m two_draws.score SCORE_DIR

It refuses while a batch is owed, so that no arm's score is read before all the judging is done. It writes
results.json and results.md into SCORE_DIR, the same from the same files every time. Every interval is 95 %, from
resampling cases; one that holds zero is no difference found, and is never called a win.
"""
import argparse
import json
import pathlib
import random
import sys
from collections import Counter

from . import judge, plan
from .findings import read

SHORT = {"claude-opus-5-6": "Opus 5.6", "claude-sonnet-5-6": "Sonnet 5.6", "claude-fable-5-2": "Fable 5.2"}


def mean(values):
    return sum(values) / len(values) if values else None


def interval(rows, fn=mean):
    """[fn(rows), low, high]: percentiles of fn over resampled rows, a row a case."""
    if not rows:
        return [None, None, None]
    rnd, seen = random.Random(plan.SEED), []
    for _ in range(plan.RESAMPLES):
        value = fn(rnd.choices(rows, k=len(rows)))
        if value is not None:
            seen.append(value)
    seen.sort()
    n = len(seen)
    return [round(v, 4) for v in (fn(rows), seen[int(0.025 * n)], seen[int(0.975 * n) - 1])]


def kappa(pairs):
    """Cohen's kappa of two judges' words; 1 where both only ever say one and the same."""
    n, a, b = len(pairs), Counter(x for x, _ in pairs), Counter(y for _, y in pairs)
    by_chance = sum(a[w] * b[w] for w in a) / n / n
    return (sum(x == y for x, y in pairs) / n - by_chance) / (1 - by_chance) if by_chance < 1 else 1.0


def name(arm):
    return f"{SHORT[arm[0]]} `{arm[1]}`"


def gap(rows):
    out = interval(rows)
    return dict(gap=out, found=out[1] > 0 or out[2] < 0)


def share_false(rows):
    judged = sum(t + f for t, f in rows)
    return sum(f for _, f in rows) / judged if judged else None


def results(cases, reviews, key, said):
    """Everything the record states. SAID is {(question, judge): {id: word}}."""
    kind = {c["id"]: c["kind"] for c in cases}
    bugs, clean = ([c for c, k in kind.items() if k == want] for want in ("bug", "clean"))
    right, same = said["true", plan.JUDGE], said["same", plan.JUDGE]
    of = {}
    for k in key:
        if not k["decoy"]:
            of.setdefault(k["review"], []).append(k)
    caught, wide, words, cost, minutes = {}, {}, {}, {}, {}
    for r in sorted(reviews, key=lambda r: r["run"]):
        at, mine = (r["case"], (r["model"], r["level"])), of.get(r["review"], [])
        caught.setdefault(at, []).append(any(k["near"] and same.get(k["id"]) == "SAME" for k in mine))
        wide.setdefault(at, []).append(any(same.get(k["id"]) == "SAME" for k in mine))
        words.setdefault(at, []).append(Counter(right.get(k["id"], "UNSURE") for k in mine))
        cost.setdefault(at[1], []).append(r["cost"])
        minutes.setdefault(at[1], []).append(r["minutes"])
    full = [c for c in bugs if all(len(caught.get((c, arm), ())) == plan.RUNS for arm in plan.ARMS)]
    one = {arm: [mean(caught[c, arm]) for c in full] for arm in plan.ARMS}
    either = {arm: [float(any(caught[c, arm])) for c in full] for arm in plan.ARMS}
    both = {arm: [float(all(caught[c, arm])) for c in full] for arm in plan.ARMS}
    price = {arm: mean(cost[arm]) for arm in plan.ARMS}

    def per_review(arm, word, some):
        return [mean([n[word] for n in words[c, arm]]) for c in some if (c, arm) in words]

    arms = {}
    for arm in plan.ARMS:
        pairs = [[sum(n[w] for n in words[c, arm]) for w in ("TRUE", "FALSE")] for c in kind if (c, arm) in words]
        arms[name(arm)] = dict(
            recall=interval(one[arm]), runs_disagree=interval([float(len(set(caught[c, arm])) > 1) for c in full]),
            either_of_two=interval(either[arm]), both_of_two=interval(both[arm]),
            recall_any_place=interval([mean(wide[c, arm]) for c in full]), cost=round(price[arm], 4),
            minutes=round(mean(minutes[arm]), 2),
            findings=interval([mean([sum(n.values()) for n in words[c, arm]]) for c in kind if (c, arm) in words]),
            false_findings=interval(per_review(arm, "FALSE", kind)), false_share=interval(pairs, share_false),
            clean={w.lower(): interval(per_review(arm, w, clean)) for w in judge.WORDS["true"]})

    def less(a, b):
        return gap([x - y for x, y in zip(a, b)])

    levels = {}
    for arm in plan.ARMS:
        levels.setdefault(arm[0], []).append(arm)
    gaps = {f"{name(a)} minus {name(b)}": less(one[a], one[b])
            for a, b in [((x, "high"), (y, "high")) for x, y in plan.AT_ONE_LEVEL] + [(v[1], v[0]) for v in levels.values()]}
    draws = {}
    for a in plan.ARMS:
        draws[f"two of {name(a)} minus one"] = dict(less(either[a], one[a]), cost_ratio=2.0)
        for b in plan.ARMS:
            ratio = 2 * price[a] / price[b]
            if a != b and 1 / plan.LIKE_COST <= ratio <= plan.LIKE_COST:
                draws[f"two of {name(a)} minus one of {name(b)}"] = dict(less(either[a], one[b]), cost_ratio=round(ratio, 3))
    strict = {arm: both[arm] for arm in plan.ARMS if arm[1] == "high"}
    second = dict(caught={name(arm): interval(v) for arm, v in strict.items()},
                  gaps={f"{name((x, 'high'))} minus {name((y, 'high'))}": less(strict[x, "high"], strict[y, "high"])
                        for x, y in plan.AT_ONE_LEVEL})
    decoy, agree = {k["id"] for k in key if k["decoy"]}, {}
    for question in judge.WORDS:
        first, other = said[question, plan.JUDGE], said[question, plan.SECOND_JUDGE]
        pairs = [(first[i], other[i]) for i in other if i in first and i not in decoy]
        agree[question] = dict(findings=len(pairs), same_word=round(mean([a == b for a, b in pairs]) or 0, 4),
                               kappa=round(kappa(pairs), 4) if pairs else None,
                               words={f"{a} / {b}": n for (a, b), n in sorted(Counter(pairs).items())})
    return dict(bug_cases=len(full), clean_cases=len(clean), reviews=len(reviews), pilot=len(full) < plan.BUG_FLOOR,
                findings=sum(not k["decoy"] for k in key), near=sum(k["near"] and not k["decoy"] for k in key), arms=arms,
                gaps=gaps, two_against_one=draws, second_reading=second,
                caught_by_none=sum(not any(any(caught[c, arm]) for arm in plan.ARMS) for c in full),
                decoys={f"{SHORT[model]}, {q}": dict(Counter(w for i, w in v.items() if i in decoy))
                        for (q, model), v in said.items()}, judges=agree)


def told(v, digits=2):
    return "none" if v[0] is None else f"{v[0]:.{digits}f} ({v[1]:.{digits}f} to {v[2]:.{digits}f})"


def tables(r):
    """results.md: the numbers as a reader meets them, each with its interval."""
    out = [f"{r['bug_cases']} bug cases and {r['clean_cases']} clean ones, {r['reviews']} reviews, {r['findings']} findings, "
           f"{r['near']} of them near a fix. {r['caught_by_none']} bugs no review caught."
           + (" With this few cases it is a pilot." if r["pilot"] else ""), "",
           "| Arm | Recall, one run | The two runs disagree | Either of two | Both of two | List price | Minutes |",
           "| --- | --- | --- | --- | --- | --- | --- |"]
    out += [f"| {n} | {told(a['recall'])} | {told(a['runs_disagree'])} | {told(a['either_of_two'])} | {told(a['both_of_two'])} "
            f"| ${a['cost']:.2f} | {a['minutes']:.1f} |" for n, a in r["arms"].items()]
    out += ["", "| Arm | Findings a review | Judged false | Share false | On clean cases: true | false | unsure | Recall, any place named |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    out += [f"| {n} | {told(a['findings'], 1)} | {told(a['false_findings'])} | {told(a['false_share'])} | "
            + " | ".join(told(a["clean"][w], 1) for w in ("true", "false", "unsure"))
            + f" | {told(a['recall_any_place'])} |" for n, a in r["arms"].items()]
    word = lambda g: "yes" if g["found"] else "no, it holds zero"
    out += ["", "| Difference in recall | Gap | A difference found |", "| --- | --- | --- |"]
    out += [f"| {n} | {told(g['gap'])} | {word(g)} |" for n, g in r["gaps"].items()]
    out += ["", "| Two runs against one | Cost ratio | Gap | A difference found |", "| --- | --- | --- | --- |"]
    out += [f"| {n} | {g['cost_ratio']:.2f} | {told(g['gap'])} | {word(g)} |" for n, g in r["two_against_one"].items()]
    out += ["", "| Second reading, both runs catch it | Gap | A difference found |", "| --- | --- | --- |"]
    out += [f"| {n} | {told(v)} | |" for n, v in r["second_reading"]["caught"].items()]
    out += [f"| {n} | {told(g['gap'])} | {word(g)} |" for n, g in r["second_reading"]["gaps"].items()]
    out += ["", "| The judges on decoys | Verdicts |", "| --- | --- |"]
    out += [f"| {n} | {', '.join(f'{w} {c}' for w, c in sorted(v.items()))} |" for n, v in r["decoys"].items()]
    out += ["", "| Two judges | Findings | The same word | Kappa | First / second |", "| --- | --- | --- | --- | --- |"]
    out += [f"| {q} | {a['findings']} | {a['same_word']:.2f} | {'none' if a['kappa'] is None else format(a['kappa'], '.2f')} | "
            f"{', '.join(f'{w}: {n}' for w, n in a['words'].items())} |" for q, a in r["judges"].items()]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("score", type=pathlib.Path)
    args = ap.parse_args(argv)
    said, owed, missing = {(q, m): {} for q in judge.WORDS for m in (plan.JUDGE, plan.SECOND_JUDGE)}, 0, 0
    for row, model in judge.wanted(read(args.score / "pool.jsonl")):
        file = args.score / "judged" / f"{row['batch']}.{model}.json"
        if not file.exists():
            owed += 1
            continue
        done = json.loads(file.read_text())
        missing += len(done["missing"])
        said[row["question"], model] |= {i: word for i, (word, _) in done["verdicts"].items()}
    if owed:
        print(f"{owed} batches are not judged yet: no score is read before they are", file=sys.stderr)
        return 1
    cases = json.loads((args.score / "corpus.json").read_text())["cases"]
    out = results(cases, read(args.score / "reviews.jsonl"), read(args.score / "key.jsonl"), said)
    out["no_verdict"] = missing
    (args.score / "results.json").write_text(json.dumps(out, indent=1) + "\n")
    (args.score / "results.md").write_text(tables(out))
    print(tables(out), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
