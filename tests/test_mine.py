import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

from tests import fixture
from two_draws import confirm, corpus, mine, plan

NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)


class Mine(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name) / "p"

    def test_squash_history(self):
        project, shas = fixture.project(self.root)
        bugs, clean = mine.mine(self.root, "dev/p", "python", NOW)
        self.assertEqual([b["pr"] for b in bugs], [2])        # 5 mends code from before the window
        bug = bugs[0]
        self.assertEqual((bug["base"], bug["head"], bug["fix"]["pr"]), (shas[1], shas[2], 4))
        self.assertEqual(bug["lines"], {"app/pages.py": [2]})
        self.assertEqual((bug["landed"], bug["fix"]["landed"]), ("2026-11-03", "2026-11-20"))
        self.assertEqual(clean, [])                           # 6 rewrote a line of 3

    def test_merge_history_gives_lines_at_the_head(self):
        _, head = fixture.merged(self.root)
        bugs, _ = mine.mine(self.root, "dev/p", "python", NOW)
        self.assertEqual([(b["pr"], b["head"], b["title"]) for b in bugs], [(2, head, "Add pages")])
        self.assertEqual(bugs[0]["lines"], {"app/pages.py": [4]})   # two lines below where its commit wrote it

    def test_a_merge_queue_names_the_pull_request_in_its_subject(self):
        _, head = fixture.merged(self.root, "{2} (#{0})\n\nWhy it was needed")
        bugs, _ = mine.mine(self.root, "dev/p", "python", NOW)
        self.assertEqual([(b["pr"], b["head"], b["title"]) for b in bugs], [(2, head, "Add pages")])

    def test_a_young_pull_request_is_not_clean(self):
        fixture.project(self.root)
        self.assertEqual(mine.mine(self.root, "dev/p", "python", datetime(2026, 11, 24, tzinfo=timezone.utc))[1], [])

    def clean(self, *later):
        project, _ = fixture.project(self.root)
        for n, (subject, files) in enumerate(later, 7):
            project.commit(f"{subject} (#{n})", "2026-11-25", **files)
        return [c["pr"] for c in mine.mine(self.root, "dev/p", "python", NOW)[1]]

    def untouched(self):
        project = fixture.Project(self.root)
        project.commit("start", "2026-10-20", **{"a_py": "x = 1\n"})
        project.commit("Add names (#3)", "2026-11-03", app__names_py=fixture.CLEAN)
        project.commit("Fix the start (#4)", "2026-11-20", **{"a_py": "x = 2\n"})
        return project

    def test_a_later_change_of_any_title_ends_a_clean_case(self):
        text = fixture.CLEAN.replace("k11", "key")
        self.assertEqual(self.clean(("Tidy up", dict(app__names_py=text.replace("rows[3]", "rows[4]")))), [])

    def test_a_later_change_that_names_it_ends_a_clean_case(self):
        said = "Guard short rows, see https://github.com/dev/p/pull/3"
        project = self.untouched()
        self.assertEqual([c["pr"] for c in mine.mine(self.root, "dev/p", "python", NOW)[1]], [3])
        project.commit(f"{said} (#9)", "2026-11-25", **{"a_py": "x = 3\n"})
        self.assertEqual(mine.mine(self.root, "dev/p", "python", NOW)[1], [])

    def test_clean_ones_come_in_the_registered_order(self):
        project = fixture.Project(self.root)
        project.commit("start", "2026-10-20", **{"a_py": "x = 1\n"})
        for n in range(2, 12):
            project.commit(f"Add names (#{n})", "2026-11-03", **{f"n{n}_py": fixture.CLEAN})
        got = mine.mine(self.root, "dev/p", "python", NOW)[1]
        every = sorted((dict(id=f"dev__p-{n}") for n in range(2, 12)), key=mine.rank)
        self.assertEqual([c["id"] for c in got], [c["id"] for c in every[:plan.PER_REPO]])

    def test_a_project_with_its_own_command_is_left_out(self):
        for n, (path, text, want) in enumerate(((".agents/skills/code-review/SKILL.md", "mine", []),
                                                (".claude/commands/code-review.md", "mine", []),
                                                ("docs/keys.md", "sk-" + "ant-made-up", []), ("notes.md", "x", [2]))):
            root = self.root.with_name(f"q{n}")
            project = fixture.Project(root)
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
            project.commit("start", "2026-10-20", **{"a_py": "x = 1\n"})
            project.commit("Add pages (#2)", "2026-11-03", app__pages_py=fixture.PAGES)
            project.commit("Fix the last page (#4)", "2026-11-20", app__pages_py=fixture.FIXED)
            self.assertEqual([b["pr"] for b in mine.mine(root, "dev/p", "python", NOW)[0]], want, path)

    def test_another_folders_page_of_that_name_is_not_a_command(self):
        tree = ".claude/commands/port.md\ndocs/code-review.md\n"
        self.assertIsNone(mine.SHADOW.search(tree))
        self.assertTrue(mine.SHADOW.search(tree + "plugin/commands/a/code-review.md\n"))

    def test_a_history_cut_inside_the_window_is_not_read(self):
        fixture.project(self.root)
        cut = self.root.with_name("cut")
        subprocess.run(["git", "clone", "-q", "--bare", "--depth", "3", f"file://{self.root}", str(cut)], check=True)
        with self.assertRaisesRegex(RuntimeError, "inside the window"):
            mine.mine(cut, "dev/p", "python", NOW)

    def test_source_files(self):
        for path, want in (("a/b.py", True), ("tests/b.py", False), ("a/test_b.py", False), ("a/b.go", False)):
            self.assertEqual(mine.is_source(path, "python"), want, path)
        for path, want in (("a/b.tsx", True), ("a/b.test.ts", False), ("a/b.d.ts", False)):
            self.assertEqual(mine.is_source(path, "typescript"), want, path)


class Confirm(unittest.TestCase):
    PR = "+++ b/a.py\n+    count = len(rows) // size\n context\n"
    FIX = "-    count = len(rows) // size\n+    count = -(-len(rows) // size)\n"

    def vote(self, **more):
        return confirm.judge(dict(introduced=True, earlier_line="count = len(rows) // size",
                                  later_line="count = -(-len(rows) // size)") | more, self.PR, self.FIX)

    def test_votes(self):
        self.assertEqual(self.vote(), "yes")
        self.assertEqual(self.vote(introduced=False), "no")
        self.assertEqual(self.vote(earlier_line="context"), "misquoted")
        self.assertEqual(self.vote(later_line=""), "misquoted")
        self.assertEqual(self.vote(introduced="yes"), "unread")
        self.assertEqual(confirm.judge(None, self.PR, self.FIX), "unread")

    def test_answer_is_read_out_of_prose(self):
        self.assertEqual(confirm.answer('So {this}: ```json\n{"introduced": false}\n```'), {"introduced": False})
        self.assertIsNone(confirm.answer("no object"))


    def test_the_command_asks_in_order_and_goes_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            top = pathlib.Path(tmp)
            project, _ = fixture.project(top / "p")
            (top / "clones").mkdir()
            (top / "p").rename(top / "clones" / "dev__p.git")
            bug = mine.mine(top / "clones" / "dev__p.git", "dev/p", "python", NOW)[0][0]
            (top / "c.jsonl").write_text("".join(json.dumps(bug | dict(id=f"dev__p-{n}")) + "\n" for n in range(9)))
            claude = top / "claude.py"
            claude.write_text("import json\nprint(json.dumps(dict(result=json.dumps(dict(introduced=True, "
                              "earlier_line='count = len(rows) // size', later_line='count = -(-len(rows) // size)'))"
                              ", total_cost_usd=0.1)))\n")
            argv = [str(top / "c.jsonl"), str(top / "clones"), "--out", str(top / "v.jsonl"), "--at-once", "2",
                    "--claude", f"{sys.executable} {claude}"]
            for _ in range(2):             # the second run finds the project's share full and asks nothing
                with contextlib.redirect_stdout(io.StringIO()) as said:
                    self.assertEqual(confirm.main(argv), 0)
                self.assertEqual(said.getvalue(), "3 bug cases confirmed; 0 candidates to ask again\n")
                rows = [json.loads(line) for line in (top / "v.jsonl").read_text().splitlines()]
                self.assertEqual([r["id"] for r in rows], [f"dev__p-{n}" for n in range(4)])


class Corpus(unittest.TestCase):
    def test_freeze(self):
        bugs = [dict(id=f"r{n % 30}-{n}", repo=f"r{n % 30}", kind="bug") for n in range(120)]
        clean = [dict(id=f"q-{n}", repo="q", kind="clean") for n in range(9)]
        yes = [dict(id=b["id"], confirmed=True) for b in bugs]
        full = corpus.freeze(bugs + clean, yes)
        self.assertEqual((full["bug"], full["clean"], full["label"]), (plan.BUG_CASES, plan.PER_REPO, "full"))
        self.assertEqual(full["cases"], sorted(full["cases"], key=mine.rank))
        self.assertEqual(corpus.freeze(list(reversed(bugs)) + clean, yes), full)      # the input's order is nothing
        self.assertEqual(corpus.freeze(bugs, yes[:plan.BUG_FLOOR - 1])["label"], "pilot")
