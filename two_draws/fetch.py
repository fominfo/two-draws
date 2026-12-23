"""Clone the sampling frame: each project's default branch, from before the window on, and nothing else.

    python -m two_draws.fetch repos.txt CLONES_DIR [--at-once 6]

Anonymous reads of public projects over https. A clone already there is kept, so a stopped fetch goes on.
"""
import argparse
import os
import pathlib
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from . import plan
from .mine import frame, whole, window_start

LEAD_DAYS = (14, 90, 365)     # history before the window, so that a line's older author is seen to be older


def fetch(name, clones):
    """None, or why the clone failed."""
    dest = clones / f"{name.replace('/', '__')}.git"
    if dest.exists():
        return None
    part = dest.with_suffix(".part")
    shutil.rmtree(part, ignore_errors=True)
    for lead in LEAD_DAYS:     # a server can refuse to deepen a clone cut by date: then it is cut earlier, afresh
        why = clone(name, part, date.fromisoformat(plan.WINDOW_START) - timedelta(days=lead))
        if not why:
            part.rename(dest)
            return None
        shutil.rmtree(part, ignore_errors=True)
    return why


def clone(name, part, since):
    """None once PART holds the history since SINCE and it is whole, or why not."""
    try:
        done = subprocess.run(
            ["git", "clone", "-q", "--bare", "--single-branch", "--no-tags", f"--shallow-since={since}",
             f"https://github.com/{name}", str(part)],
            capture_output=True, text=True, timeout=1800, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        return "timed out"
    if done.returncode:
        return done.stderr.strip()[-200:] or f"git exited {done.returncode}"
    for _ in range(8):         # a merge of an old branch can cut the history short: go back until it is whole
        if whole(part, window_start()):
            break
        more = subprocess.run(["git", "-C", str(part), "fetch", "-q", "--no-tags", "--deepen=1000", "origin", "HEAD"],
                              capture_output=True, text=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        if more.returncode:
            return more.stderr.strip()[-200:] or "the history could not be deepened"
    else:
        return "the history still begins inside the window"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("repos")
    ap.add_argument("clones")
    ap.add_argument("--at-once", type=int, default=6)
    args = ap.parse_args(argv)
    clones = pathlib.Path(args.clones)
    clones.mkdir(parents=True, exist_ok=True)
    names = [name for _, name in frame(args.repos)]
    with ThreadPoolExecutor(args.at_once) as pool:
        failed = [(name, why) for name, why in zip(names, pool.map(lambda n: fetch(n, clones), names)) if why]
    for name, why in failed:
        print(f"{name}: {why}", file=sys.stderr)
    print(f"{len(names) - len(failed)} of {len(names)} projects cloned")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
