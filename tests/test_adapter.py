import json
import pathlib
import subprocess
import tarfile
import tempfile
import tomllib
import unittest
from datetime import datetime, timezone

from tests import fixture
from two_draws import adapter, mine, plan


class Adapter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.project, self.shas = fixture.project(self.tmp / "p")
        self.clone = self.tmp / "clones" / "dev__p.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.tmp / "p"), str(self.clone)], check=True)
        self.case = mine.mine(self.clone, "dev/p", "python", datetime(2026, 12, 23, tzinfo=timezone.utc))[0][0]

    def test_the_cut_ends_at_the_head(self):
        repo = adapter.cut(self.clone, self.case, self.tmp / "cut")
        self.assertEqual(mine.git(repo, "rev-parse", "HEAD", "main").split(), [self.shas[2], self.shas[1]])
        self.assertEqual(mine.git(repo, "remote"), "")
        self.assertEqual(mine.git(repo, "status", "--porcelain"), "")
        for later in (3, 4, 5, 6):
            with self.assertRaises(RuntimeError):
                mine.git(repo, "cat-file", "-e", self.shas[later])
        self.assertFalse((repo / ".git" / "FETCH_HEAD").exists())

    def test_a_cut_holding_a_later_commit_is_refused(self):
        with self.assertRaises(RuntimeError):
            adapter.cut(self.clone, self.case | dict(base=self.shas[4]), self.tmp / "cut")

    def test_tasks(self):
        rows = adapter.adapt(dict(cases=[self.case]), self.tmp / "clones", self.tmp / "tasks")
        self.assertEqual(rows, [dict(case="dev__p-2", task="c001")])
        folder = self.tmp / "tasks" / "c001"
        self.assertEqual((folder / "instruction.md").read_text(),
                         f"/code-review <level> --include-nits --include-pre-existing --max-findings all "
                         f"{self.shas[1]}...{self.shas[2]}\n")
        task = tomllib.loads((folder / "task.toml").read_text())
        self.assertEqual(task["environment"]["network_mode"], "allowlist")
        self.assertEqual(task["environment"]["docker_image"], adapter.image("c001"))
        self.assertEqual(task["environment"]["allowed_hosts"], list(plan.ALLOWED_HOSTS))
        self.assertIn(f"two-draws-base:{plan.CLAUDE_CODE}", (folder / "environment" / "Dockerfile").read_text())
        for path in (p for p in folder.rglob("*") if p.is_file() and p.suffix != ".tar"):
            self.assertNotIn(self.case["fix"]["head"], path.read_text())
            self.assertNotIn("dev__p", path.read_text())
        with tarfile.open(folder / "environment" / "repo.tar") as tar:
            self.assertIn("./app/pages.py", tar.getnames())
        self.assertEqual(json.loads((self.tmp / "tasks" / "manifest.json").read_text()), rows)
        with self.assertRaises(RuntimeError):
            adapter.adapt(dict(cases=[self.case]), self.tmp / "clones", self.tmp / "tasks")

    def test_images(self):
        for name in ("c001", "c002", "c003"):
            (self.tmp / "tasks" / name / "environment").mkdir(parents=True)
        engine = self.tmp / "engine"          # c001 is there already, c003 does not build
        engine.write_text(f"""#!/bin/sh
case "$1 $*" in "image "*c001) exit 0 ;; "image "*) exit 1 ;; *c003*) exit 1 ;; esac
echo "$4" >> {self.tmp}/built
""")
        engine.chmod(0o755)
        self.assertEqual(adapter.build(self.tmp / "tasks", str(engine)), ["c003"])
        self.assertEqual((self.tmp / "built").read_text().split(), [adapter.image("c002")])
