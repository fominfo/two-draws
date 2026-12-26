"""Where a fix changed the code, in the line numbers a reviewer saw, and whether a finding points there."""
import re

from . import plan
from .mine import HUNK, git


def hunks(repo, a, b):
    """{path at B: (path at A, [(start at A, count, start at B, count)])} of a diff, renames followed. A file B lacks
    stands under its path at A, and one A lacks has None for that."""
    out, old, new, heading = {}, None, None, False
    for line in git(repo, "diff", "-U0", "-M", "--no-color", "--no-ext-diff", a, b).split("\n"):
        if line.startswith("diff --git "):
            old, new, heading = None, None, True
        elif m := HUNK.match(line):
            heading = False
            out[new][1].append((int(m[1]), int(m[2] or 1), int(m[3]), int(m[4] or 1)))
        elif heading and (m := re.match(r"(?:rename from |--- a/)(.*?)\t?$", line)):
            old = m[1]
        elif heading and (m := re.match(r"(?:rename to |\+\+\+ (?:b/|(?=/dev/null)))(.*?)\t?$", line)):
            new = old if m[1] == "/dev/null" else m[1]
            out[new] = (old, [])
    return out


def back(line, changes):
    """Line LINE of a file after CHANGES, as a line of the file before them: the nearest one where it was not there."""
    shift = 0
    for old, olds, new, news in changes:
        if news and new <= line < new + news:
            return max(1, min(old + line - new, old + max(olds, 1) - 1))
        if line < new or (not news and line == new):
            break
        shift = (old + olds if olds else old + 1) - (new + news if news else new + 1)
    return line + shift


def fixed(repo, case):
    """{path: [(first, last)]} at the pull request's head: every line the fix changed, and both sides of what it added."""
    since, out = hunks(repo, case["head"], case["fix"]["base"]), {}
    there = set(git(repo, "ls-tree", "-r", "--name-only", case["head"]).splitlines())
    for path, changes in hunks(repo, case["fix"]["base"], case["fix"]["head"]).values():
        then, moved = since.get(path, (path, []))
        if then not in there:
            continue                   # the fix's own new file, or one that came after the pull request
        for start, count, _, _ in changes:
            ends = (start, start + count - 1) if count else (max(start, 1), start + 1)
            out.setdefault(then, []).append(tuple(back(n, moved) for n in ends))
    for path, lines in case["lines"].items():
        out.setdefault(path, []).extend((n, n) for n in lines)
    return {path: sorted(set(ranges)) for path, ranges in out.items()}


def resolve(path, there):
    """The file a finding means: its path, or the one file whose path ends in it."""
    if path in there:
        return path
    ends = [p for p in there if p.endswith("/" + path)]
    return ends[0] if len(ends) == 1 else None


def near(spot, lines):
    """Whether a place (path, first, last) is in the right file and within the registered distance."""
    path, low, high = spot
    return low is not None and any(low <= b + plan.NEAR_LINES and high >= a - plan.NEAR_LINES for a, b in lines.get(path, ()))
