"""One Harbor task for each case and level, from the frozen corpus.

    python -m two_draws.adapter corpus.json CLONES_DIR TASKS_DIR

A task holds a repository cut at the pull request's head: that commit, its history to a fixed depth, two branches, no
remote, no tag and no later commit. Nothing in a task names the fix, the kind of the case or where the bug is.
"""
import argparse
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile

from . import plan
from .mine import git

DEPTH = 60
TASK = """schema_version = "1.4"

[task]
name = "two-draws/{name}"
version = "1.0.0"

[agent]
timeout_sec = 3600.0

[environment]
network_mode = "allowlist"
allowed_hosts = [{hosts}]
build_timeout_sec = 900.0
os = "linux"
cpus = 2
memory_mb = 4096
"""


def cut(clone, case, dest):
    """A repository at DEST that ends at the case's head. Raises when anything later came along."""
    clone, dest = pathlib.Path(clone).resolve(), pathlib.Path(dest)
    subprocess.run(["git", "init", "-q", "-b", "main", str(dest)], check=True)
    git(dest, "fetch", "-q", "--no-tags", f"--depth={DEPTH}", "--upload-pack",
        "git -c uploadpack.allowAnySHA1InWant=true upload-pack", f"file://{clone}", case["head"], case["base"])
    git(dest, "update-ref", "refs/heads/main", case["base"])
    git(dest, "checkout", "-q", "-B", "change", case["head"])
    for left in ("FETCH_HEAD", "ORIG_HEAD", "logs"):
        path = dest / ".git" / left
        shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
    if git(dest, "merge-base", case["base"], case["head"]).strip() != case["base"]:
        raise RuntimeError(f"{case['id']}: the base is not the fork point inside the cut history")
    # every object, reachable or not: a later commit in the pack would be there for a reviewer to find
    objects = git(dest, "cat-file", "--batch-all-objects", "--batch-check=%(objectname) %(objecttype)").splitlines()
    commits = {line.split()[0] for line in objects if line.endswith(" commit")}
    known = set(git(dest, "rev-list", case["head"], case["base"]).split())
    if commits - known or git(dest, "remote").strip() or git(dest, "tag").strip():
        raise RuntimeError(f"{case['id']}: the cut clone holds more than the pull request")
    return dest


def write_task(case, repo_tar, folder, name, level):
    env = folder / "environment"
    env.mkdir(parents=True)
    shutil.copyfile(repo_tar, env / "repo.tar")
    (env / "Dockerfile").write_text(f"FROM localhost/two-draws-base:{plan.CLAUDE_CODE}\nADD repo.tar /app/\n")
    hosts = ", ".join(json.dumps(h) for h in plan.ALLOWED_HOSTS)
    (folder / "task.toml").write_text(TASK.format(name=name, hosts=hosts))
    (folder / "instruction.md").write_text(plan.prompt(level, case["base"], case["head"]))


def adapt(corpus, clones, tasks):
    """Write the tasks; returns the manifest rows, one a case, in the corpus's order."""
    tasks = pathlib.Path(tasks)
    if tasks.exists() and any(tasks.iterdir()):
        raise RuntimeError(f"{tasks} is not empty: a task folder is written once")
    done, tasks = tasks, tasks.with_name(tasks.name + ".part")
    shutil.rmtree(tasks, ignore_errors=True)
    tasks.mkdir(parents=True)
    rows = []
    for number, case in enumerate(corpus["cases"], 1):
        row = dict(case=case["id"], tasks={level: f"c{number:03d}-{level}" for level in plan.LEVELS})
        with tempfile.TemporaryDirectory() as tmp:
            repo = cut(pathlib.Path(clones) / f"{case['repo'].replace('/', '__')}.git", case, f"{tmp}/repo")
            subprocess.run(["tar", "--sort=name", "--owner=0", "--group=0", "--numeric-owner",
                            "-C", str(repo), "-cf", f"{tmp}/repo.tar", "."], check=True)
            for level, name in row["tasks"].items():
                write_task(case, f"{tmp}/repo.tar", tasks / name, name, level)
        rows.append(row)
    (tasks / "manifest.json").write_text(json.dumps(rows, indent=1) + "\n")
    if done.exists():
        done.rmdir()
    tasks.rename(done)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("corpus")
    ap.add_argument("clones")
    ap.add_argument("tasks")
    args = ap.parse_args(argv)
    rows = adapt(json.loads(pathlib.Path(args.corpus).read_text()), args.clones, args.tasks)
    print(f"{len(rows)} cases, {len(rows) * len(plan.LEVELS)} tasks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
