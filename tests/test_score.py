import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from tests import fixture
from two_draws import findings, judge, place, plan, pool, score

ANSWER = """One correction: 2. below stands.

3 findings (1 security, 1 pre-existing, 1 nit):

1. Security · Pre-existing `/app/app/pages.py:2`: The last page is dropped. See `app/sum.py:4-6`.

   Failure scenario: 5 rows, a size of 2.

2. `app/pages.py:5-7`: Two.
   1. a step inside it

3. Nit `README`: Three.

A remark after the list.
"""
# A stand-in for Claude Code: it answers what `mode` beside it says and logs the model it was asked for
CLAUDE = r'''
import json, pathlib, re, sys
here = pathlib.Path(sys.argv[0]).parent; mode = (here / "mode").read_text(); text = sys.stdin.read()
model = sys.argv[sys.argv.index("--model") + 1]; assert sys.argv[sys.argv.index("--tools") + 1] == ""
ids = re.findall(r"^\[(f[0-9a-f]{9})\]", text, re.M)
with (here / "asked").open("a") as log: log.write(json.dumps([model, ids, text]) + "\n")
if "and are FALSE" in text:
    said = json.dumps([dict(path="app/pages.py", line=n, finding=f"decoy {n} is wrong." + (" Fix: mend it.\n\nFailure scenario: always." if n != 12 else ""), refuted_by=line) for n, line in
        [(2, "count = len(rows) // size"), (3, "no such line"), (4, "for n in range(count):"), (9, "out = [rows]"), (1, "def pages(rows, size):"), (12, "return out, first, last")]])
elif "SAME:" in text: said = "\n".join(f"{i} SAME: x" for i in ids)
else:
    ids = ids[:-1] if mode == "short" and len(ids) > 1 else ids
    said = "thinking\n" + "\n".join(f"{i} {'TRUE' if 'decoy 4' in text.split(i)[1].split('[f')[0] else 'FALSE'}: x" for i in ids)
print(json.dumps(dict(subtype="success", result=said, total_cost_usd=0.5, modelUsage={"claude-x" if mode == "other" else model: {}})))
'''


def bench(root, mode="plain"):
    """(clones, case, the stand-in's command) of the fixture's pull request 2, whose fix is 4."""
    root = pathlib.Path(root)
    _, shas = fixture.project(root / "clones" / "dev__app.git")
    (root / "claude.py").write_text(CLAUDE)
    (root / "mode").write_text(mode)
    case = dict(id="dev__app-2", repo="dev/app", kind="bug", title="Add pages", base=shas[1], head=shas[2],
                lines={"app/pages.py": [2]}, fix=dict(title="Fix the last page", base=shas[3], head=shas[4]))
    return root / "clones", case, [sys.executable, str(root / "claude.py")]


class Findings(unittest.TestCase):
    def test_the_list_is_read_as_the_command_writes_it(self):
        one, two, three = findings.parse(ANSWER)
        self.assertEqual(one["place"], ["app/pages.py", 2, 2])
        self.assertEqual(one["named"], [["app/sum.py", 4, 6]])
        self.assertTrue(one["text"].startswith("The last page is dropped."))
        self.assertIn("Failure scenario: 5 rows", one["text"])
        self.assertEqual((two["place"], two["text"]), (["app/pages.py", 5, 7], "Two.\n1. a step inside it"))
        self.assertEqual((three["place"], three["text"]), (["README", None, None], "Three."))
        self.assertEqual(findings.parse("Code review found no issues."), [])
        for broken in (ANSWER.replace("3 findings", "4 findings"), "", "Something else."):
            with self.assertRaises(ValueError):
                findings.parse(broken)

    def test_the_void_gate(self):
        def row(n, void=None):
            return dict(task="c001", trial=f"t{n}", model="claude-opus-5-6", level="high", void=void)
        self.assertEqual(findings.gate([row(1), row(2)], [row(1), row(2)], {"c001"}), [])
        self.assertIn("bear out", findings.gate([row(1)], [row(1, "an empty answer")], {"c001"})[0])
        self.assertIn("1 of 2 reviews are void", findings.gate([row(1), row(2, "x")], [row(1), row(2, "x")], {"c001"})[0])
        self.assertIn("not registered", findings.gate(*[[row(1), row(2), row(3)]] * 2, {"c001"})[0])


class Place(unittest.TestCase):
    def test_a_line_goes_back_through_a_change(self):
        added, dropped, rewritten = (4, 0, 5, 2), (10, 2, 11, 0), (20, 2, 19, 3)
        changes = [added, dropped, rewritten]
        self.assertEqual([place.back(n, changes) for n in (4, 5, 6, 7, 11, 12, 18, 19, 21, 22)],
                         [4, 4, 4, 5, 9, 12, 18, 20, 21, 22])

    def test_the_fix_is_placed_at_the_head_the_reviewer_saw(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = fixture.Project(tmp)
            base = p.commit("start (#1)", "2026-11-01", app__sum_py=fixture.GOOD)
            head = p.commit("pages (#2)", "2026-11-02", app__pages_py=fixture.PAGES)
            p.commit("header (#3)", "2026-11-03", app__pages_py="# a\n# b\n" + fixture.PAGES)
            p.run("mv", "app/pages.py", "app/paging.py")
            then = p.commit("move (#4)", "2026-11-04")
            fix = p.commit("fix (#5)", "2026-11-05", app__paging_py="# a\n# b\n" + fixture.FIXED, tests__new_py="x = 1\n")
            case = dict(base=base, head=head, fix=dict(base=then, head=fix), lines={"app/pages.py": [2]})
            self.assertEqual(place.fixed(tmp, case), {"app/pages.py": [(2, 2)]})

    def test_near_is_the_right_file_within_the_registered_lines(self):
        lines = {"a.py": [(20, 22)]}
        self.assertEqual([place.near(("a.py", n, n), lines) for n in (9, 10, 32, 33)], [False, True, True, False])
        self.assertTrue(place.near(("a.py", 1, 40), lines))
        self.assertFalse(place.near(("b.py", 20, 20), lines) or place.near(("a.py", None, None), lines))
        there = {"x/a.py", "y/b.py", "z/b.py"}
        self.assertEqual([place.resolve(p, there) for p in ("x/a.py", "a.py", "b.py")], ["x/a.py", "x/a.py", None])
        self.assertIn(f"within {plan.NEAR_LINES} lines", (pathlib.Path(__file__).parent.parent / "PREREGISTRATION.md").read_text())


class Judge(unittest.TestCase):
    def test_the_answer_forms_the_pilot_met(self):
        text = ("f000000001 mentioned in passing\n**f000000001** TRUE — yes\n- f000000002 FALSE: no\nf000000003 UNSURE\n"
                "f000000004 MAYBE: x\nf000000001 FALSE: on a second look")
        self.assertEqual(judge.parse(text, "true"), {"f000000001": ["FALSE", "on a second look"], "f000000002": ["FALSE", "no"],
                                                     "f000000003": ["UNSURE", ""]})

    def test_another_models_answer_is_void_and_a_gap_is_asked_again(self):
        items = [dict(id=f"f00000000{n}", place=["app/pages.py", 2, 2], text=f"text {n}", named=[]) for n in (1, 2)]
        row = dict(batch="b", question="true", case="dev__app-2", items=items)
        for mode, verdicts, asked in (("other", 0, 2), ("short", 2, 2), ("plain", 2, 1)):
            with self.subTest(mode), tempfile.TemporaryDirectory() as tmp:
                clones, case, claude = bench(tmp, mode)
                done = judge.one(row, plan.JUDGE, case, judge.clone(clones, case), claude)
                self.assertEqual((len(done["verdicts"]), done["cost"]), (verdicts, asked * 0.5))
                self.assertEqual("answered by claude-x" in done["notes"], mode == "other")


class Pool(unittest.TestCase):
    def test_from_the_pool_to_the_score_and_what_a_judge_is_shown(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            clones, case, claude = bench(tmp)
            out = pathlib.Path(tmp) / "score"
            out.mkdir()
            (out / "corpus.json").write_text(json.dumps(dict(cases=[case])))
            reviews, found = [], []
            for model, level in plan.ARMS:
                for run in (1, 2):
                    name = findings.blind(model, level, run)
                    reviews.append(dict(review=name, case=case["id"], model=model, level=level, run=run, cost=1.0, minutes=2.0))
                    found.append(dict(id=findings.blind(name), review=name, case=case["id"], named=[], text="the last page is lost",
                                      place=["pages.py", 2 if (level, run) == ("high", 1) else 40, 40 if run == 2 else 2]))
            findings.write(out / "reviews.jsonl", reviews)
            findings.write(out / "findings.jsonl", found)
            line = " ".join(claude)
            self.assertEqual(pool.main([str(out), str(clones), "--claude", line]), 0)
            key = {k["id"]: k for k in findings.read(out / "key.jsonl")}
            # six were written: one quotes a line that is not there, one has not the form of a finding, one was judged true
            self.assertEqual(sum(k["decoy"] for k in key.values()), 3)
            blind = (out / "pool.jsonl").read_text()
            for tell in ("decoy\"", "review", "claude", "opus", "level", "\"run\"", "near"):
                self.assertNotIn(tell, blind)
            self.assertEqual(score.main([str(out)]), 1)             # nothing is scored while a batch is owed
            (pathlib.Path(tmp) / "mode").write_text("short")        # nor while a finding in one has no verdict
            row = next(r for r in findings.read(out / "pool.jsonl") if r["question"] == "true")
            (out / "judged").mkdir()
            half = dict(verdicts={row["items"][0]["id"]: ["TRUE", "x"]}, cost=1.0, notes=[None], missing=[i["id"] for i in row["items"][1:]])
            (out / "judged" / f"{row['batch']}.{plan.JUDGE}.json").write_text(json.dumps(half))
            self.assertEqual(score.main([str(out)]), 1)
            self.assertFalse((out / "results.json").exists())
            self.assertEqual(judge.main([str(out), str(clones), "--budget", "0", "--claude", line]), 1)
            self.assertEqual(judge.main([str(out), str(clones), "--budget", "99", "--claude", line]), 0)
            self.assertEqual(score.main([str(out)]), 0)
            whole = json.loads((out / "judged" / f"{row['batch']}.{plan.JUDGE}.json").read_text())
            self.assertEqual((whole["missing"], whole["verdicts"][row["items"][0]["id"]]), ([], ["TRUE", "x"]))
            for model, _, text in map(json.loads, (pathlib.Path(tmp) / "asked").read_text().splitlines()):
                shown = text.split("THE FINDINGS:")[-1]
                self.assertNotRegex(shown, r"(?i)opus|sonnet|fable|xhigh")
                self.assertEqual("LATER, titled" in text, "SAME:" in text)      # `true` is asked without the fix
            first = (out / "results.json").read_text()
            score.main([str(out)])
            self.assertEqual((out / "results.json").read_text(), first)
            self.assertEqual(json.loads(first)["decoys"]["Opus 5.6, true"], {"FALSE": 3})


class Score(unittest.TestCase):
    def results(self, hits, decoy_says="SAME"):
        """HITS: {(case number, arm, run)} whose one finding is near and the same defect; every case has a decoy."""
        cases = [dict(id=f"c{n}", kind="bug") for n in range(4)] + [dict(id="c9", kind="clean")]
        reviews, key, said = [], [], {(q, m): {} for q in judge.WORDS for m in (plan.JUDGE, plan.SECOND_JUDGE)}
        for c in cases:
            key.append(dict(id=f"d{c['id']}", case=c["id"], review=None, decoy=True, near=True))
            said["same", plan.JUDGE][f"d{c['id']}"] = decoy_says
            for arm in plan.ARMS:
                for run in (1, 2):
                    i = f"{c['id']}-{arm}-{run}"
                    reviews.append(dict(review=i, case=c["id"], model=arm[0], level=arm[1], run=run, minutes=1.0,
                                        cost=2.0 if arm[1] == "xhigh" else 1.0))
                    key.append(dict(id=i, case=c["id"], review=i, decoy=False, near=run == 1))
                    said["same", plan.JUDGE][i] = "SAME" if (int(c["id"][1]), arm, run) in hits else "OTHER"
                    said["true", plan.JUDGE][i] = "FALSE" if c["kind"] == "clean" and run == 2 else "TRUE"
        return score.results(cases, reviews, key, said)

    def test_what_counts_as_caught(self):
        opus, sonnet = plan.ARMS[0], plan.ARMS[2]
        out = self.results({(n, opus, 1) for n in range(4)} | {(0, opus, 2)} | {(0, sonnet, 2)})
        a, b = out["arms"]["Opus 5.6 `high`"], out["arms"]["Sonnet 5.6 `high`"]
        self.assertEqual((a["recall"], a["runs_disagree"], a["either_of_two"], a["both_of_two"]),
                         ([0.5] * 3, [1.0] * 3, [1.0] * 3, [0.0] * 3))    # the second run's hit is far from the fix
        self.assertEqual((b["recall"][0], b["recall_any_place"][0]), (0.0, 0.125))
        self.assertEqual((a["clean"]["false"][0], a["clean"]["true"][0], a["false_share"][0]), (0.5, 0.5, 0.1))
        gap = out["gaps"]["Opus 5.6 `high` minus Sonnet 5.6 `high`"]
        self.assertEqual((gap["gap"][0], gap["found"]), (0.5, True))
        self.assertFalse(out["gaps"]["Fable 5.2 `high` minus Sonnet 5.6 `high`"]["found"])      # no gap at all
        self.assertIn("two of Opus 5.6 `high` minus one of Opus 5.6 `xhigh`", out["two_against_one"])
        self.assertEqual((out["bug_cases"], out["pilot"], out["caught_by_none"]), (4, True, 0))

    def test_a_decoy_never_counts_for_a_review(self):
        self.assertEqual({a["recall"][0] for a in self.results(set())["arms"].values()}, {0.0})

    def test_the_statistics(self):
        self.assertEqual(score.interval([1.0, 1.0]), [1.0, 1.0, 1.0])
        low, high = score.interval([0.0, 1.0] * 26)[1:]
        self.assertTrue(0.35 < low < 0.38 and 0.62 < high < 0.65)
        self.assertFalse(score.gap([1.0, -1.0, 0.5, -0.5])["found"])
        self.assertEqual(score.kappa([("A", "A"), ("B", "B")]), 1.0)
        self.assertAlmostEqual(score.kappa([("A", "A"), ("A", "B"), ("B", "A"), ("B", "B")]), 0.0)
        self.assertIsNone(score.share_false([[0, 0]]))
