"""A small project with known pull requests, built commit by commit with fixed dates."""
import os
import pathlib
import subprocess

GOOD = "def total(items):\n    out = 0\n    for item in items:\n        out += item\n    return out\n"
# pull request 2 adds this; its range() drops the last page
PAGES = ("def pages(rows, size):\n    count = len(rows) // size\n    out = []\n    for n in range(count):\n"
         "        start = n * size\n        stop = start + size\n        out.append(rows[start:stop])\n"
         "    if not out:\n        out = [rows]\n    first = out[0]\n    last = out[-1]\n    return out, first, last\n")
FIXED = PAGES.replace("    count = len(rows) // size\n", "    count = -(-len(rows) // size)\n")
CLEAN = "def names(rows):\n" + "".join(f"    k{n} = rows[{n}]\n" for n in range(12)) + "    return k0\n"


class Project:
    def __init__(self, root):
        self.root = pathlib.Path(root)
        self.run("init", "-q", "-b", "main", str(self.root), cwd=None)

    def run(self, *args, day="2026-10-20", cwd=True):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        for who in ("AUTHOR", "COMMITTER"):
            env |= {f"GIT_{who}_NAME": "dev", f"GIT_{who}_EMAIL": "dev",
                    f"GIT_{who}_DATE": f"{day}T12:00:00Z"}
        done = subprocess.run(["git", *args], cwd=self.root if cwd else None, env=env, check=True,
                              capture_output=True, text=True)
        return done.stdout.strip()

    def commit(self, subject, day, **files):
        for name, text in files.items():
            path = self.root / name.replace("__", "/").replace("_py", ".py")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.run("add", "-A")
        self.run("commit", "-q", "-m", subject, day=day)
        return self.run("rev-parse", "HEAD")


def project(root):
    """1 is old code; 2 adds a bug; 3 adds a file; 4 fixes 2; 5 fixes old code; 6 changes one line of 3."""
    p = Project(root)
    shas = {1: p.commit("Add totals (#1)", "2026-10-20", app__sum_py=GOOD)}
    shas[2] = p.commit("Add pages (#2)", "2026-11-03", app__pages_py=PAGES)
    shas[3] = p.commit("Add names (#3)", "2026-11-04", app__names_py=CLEAN)
    shas[4] = p.commit("Fix the last page being dropped (#4)", "2026-11-20", app__pages_py=FIXED)
    shas[5] = p.commit("Fix total of an empty list (#5)", "2026-11-21",
                       app__sum_py=GOOD.replace("    out = 0\n", "    out = 0 if items else None\n"))
    shas[6] = p.commit("Fix typo (#6)", "2026-11-22", app__names_py=CLEAN.replace("k11", "key"))
    return p, shas


def merged(root, subject="Merge pull request #{0} from dev/{1}\n\n{2}"):
    """The same bug on a project that merges: 2 is a two-commit branch, 4 its fix, both landed by merge commits."""
    p = Project(root)
    p.commit("start", "2026-10-20", app__sum_py=GOOD)
    p.run("switch", "-q", "-c", "two")
    p.commit("pages", "2026-11-02", app__pages_py=PAGES)
    head = p.commit("a header above it", "2026-11-03", app__pages_py="# pages\n\n" + PAGES)
    p.run("switch", "-q", "main")
    p.run("merge", "-q", "--no-ff", "two", "-m", subject.format(2, "two", "Add pages"), day="2026-11-04")
    p.run("switch", "-q", "-c", "four")
    p.commit("count", "2026-11-19", app__pages_py="# pages\n\n" + FIXED)
    p.run("switch", "-q", "main")
    p.run("merge", "-q", "--no-ff", "four", "-m", subject.format(4, "four", "Fix the last page"), day="2026-11-20")
    return p, head
