"""The miner: pull requests whose bug was fixed by a later pull request, read from local clones alone (SZZ).

    python -m two_draws.mine REPOS_FILE CLONES_DIR --out candidates.jsonl [--at-once 1]

REPOS_FILE holds `language owner/name` lines, the sampling frame; CLONES_DIR holds a bare `owner__name.git` for each,
with history from before the window. For every change on the default branch that names its pull request (a squash
commit or a merge queue's merge, `… (#12)`, or `Merge pull request #12`) and says it is a fix, the source lines it
removed are blamed at its base. When one other pull request, landed inside the window, wrote more than half of them,
the pair is a candidate. A clean candidate is a pull request old enough whose every source line still stands on the
default branch and whose number no later change names. Nothing is fetched here.
"""
import argparse
import hashlib
import json
import pathlib
import re
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import plan

SQUASH = re.compile(r"\(#(\d+)\)\s*$")
MERGE = re.compile(r"^Merge pull request #(\d+) ")
FIX = re.compile(r"\b(fix(es|ed)?|bug|regression|crash|panic|deadlock|leak|incorrect|wrong)\b", re.I)
NOT_FIX = re.compile(r"^(revert|docs?|test|tests|ci|chore|build|style|release|deps|bump)\b|"
                     r"\b(typos?|lint|flak(y|e)|changelog|docstring|spelling)\b", re.I)
SOURCE = {"python": (".py",), "typescript": (".ts", ".tsx"), "go": (".go",), "rust": (".rs",)}
NOT_SOURCE = re.compile(r"(^|/)(tests?|__tests__|testdata|fixtures?|docs?|examples?|vendor|node_modules|generated|"
                        r"benches|benchmarks|e2e|migrations)/|(_test\.go|_test\.py|(^|/)test_[^/]*\.py|conftest\.py|"
                        r"\.(test|spec|stories)\.tsx?|\.d\.ts|\.pb\.go|_generated\.go|(^|/)tests\.rs)$")
# a project's own command of this name would run in the place of the one under test
SHADOW = re.compile(r"(^|/)(skills/code-review/SKILL\.md|commands/([^/\n]+/)*code-review\.md)$", re.M)
KEY_SHAPE = "sk-" + "ant-[A-Za-z0-9]"     # the credential scan could not tell such a text from a leak
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), "-c", "core.quotePath=false", *args], capture_output=True)
    if done.returncode:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()[:200]}")
    return done.stdout.decode("utf-8", "replace")


def is_source(path, language):
    return path.endswith(SOURCE[language]) and not NOT_SOURCE.search(path)


def whole(repo, start):
    """Whether the clone's first-parent history begins before START. A shallow clone can end inside the window: a
    merge whose branch holds only old commits becomes its edge, and everything before it is hidden."""
    return int(git(repo, "log", "--first-parent", "--format=%ct", "HEAD").split()[-1]) < start


def window_start():
    return datetime.fromisoformat(plan.WINDOW_START).replace(tzinfo=timezone.utc).timestamp()


def landed_prs(repo):
    """The default branch's pull requests, oldest first: {pr, title, base, head, landed, commits}.
    A commit whose parent the clone does not hold is left out: it is older than the history we read."""
    prs = []
    fmt = "%H%x1f%P%x1f%ct%x1f%s%x1f%b%x1e"
    for record in git(repo, "log", "--first-parent", "--reverse", f"--format={fmt}", "HEAD").split("\x1e"):
        if not record.strip():
            continue
        sha, parents, when, subject, body = record.lstrip("\n").split("\x1f")
        parents = parents.split()
        merge, squash = MERGE.match(subject), SQUASH.search(subject)
        if len(parents) == 2 and (merge or squash):
            try:
                base = git(repo, "merge-base", *parents).strip()
            except RuntimeError:
                continue       # the fork point is outside the shallow history
            title = (next((line for line in body.splitlines() if line.strip()), subject) if merge
                     else SQUASH.sub("", subject).strip())
            commits = git(repo, "rev-list", f"{parents[0]}..{parents[1]}").split()
            prs.append(dict(pr=int((merge or squash)[1]), title=title, base=base, head=parents[1], landed=int(when),
                            commits=commits, landing=sha))
        elif len(parents) == 1 and squash:
            prs.append(dict(pr=int(squash[1]), title=SQUASH.sub("", subject).strip(), base=parents[0], head=sha,
                            landed=int(when), commits=[sha], landing=sha))
    return prs


def changed(repo, base, head, language):
    """{old path: ([removed ranges], added count)} for the source files a change touches, renames followed."""
    files, path, old = {}, None, None
    for line in git(repo, "diff", "-U0", "-M", "--no-color", "--no-ext-diff", base, head).split("\n"):
        if line.startswith("diff --git "):
            path = old = None
        elif line.startswith("--- ") and path is None:
            old = line[6:] if line.startswith("--- a/") else None
        elif line.startswith("+++ ") and path is None:
            path = line[6:] if line.startswith("+++ b/") else old
            path = path if path and is_source(path, language) else ""
            if path:
                files.setdefault(old or path, ([], 0))
        elif path and (hunk := HUNK.match(line)):
            ranges, added = files[old or path]
            count = int(hunk[2] or 1)
            if count:
                ranges.append((int(hunk[1]), int(hunk[1]) + count - 1))
            files[old or path] = (ranges, added + int(hunk[4] or 1))
    return files


def blamed(repo, rev, path, ranges):
    """[(commit, its line number, its path, text)] for the lines, whitespace-only changes looked through."""
    spans = [arg for a, b in ranges for arg in ("-L", f"{a},{b}")]
    out, commit, line_no, names = [], None, 0, {}
    for line in git(repo, "blame", "-w", "--porcelain", *spans, rev, "--", path).split("\n"):
        if head := re.match(r"^([0-9a-f]{40}) (\d+) \d+", line):
            commit, line_no = head[1], int(head[2])
        elif line.startswith("filename "):
            names[commit] = line[9:]
        elif line.startswith("\t") and re.search(r"\w", line):
            out.append((commit, line_no, names.get(commit, path), line[1:]))
    return out


def lines_at_head(repo, head, wanted):
    """Where the blamed lines sit at the introducing pull request's head: {path: [line numbers]}."""
    found = {}
    for path in sorted({p for _, _, p, _ in wanted}):
        keys = {(c, n) for c, n, p, _ in wanted if p == path}
        try:
            text = git(repo, "blame", "-w", "--porcelain", head, "--", path)
        except RuntimeError:
            continue           # the path was renamed again inside the pull request
        for m in re.finditer(r"^([0-9a-f]{40}) (\d+) (\d+)", text, re.M):
            if (m[1], int(m[2])) in keys:
                found.setdefault(path, []).append(int(m[3]))
    return found


def day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def fits(repo, pr, language):
    """Whether a pull request can be a case: its size and history, no command of its own under our command's name, and
    no text shaped like the vendor's keys."""
    files = changed(repo, pr["base"], pr["head"], language)
    added = sum(n for _, n in files.values())
    return (plan.PR_ADDED_MIN <= added <= plan.PR_ADDED_MAX and len(files) <= plan.PR_FILES_MAX
            and len(pr["commits"]) <= plan.PR_COMMITS_MAX
            and not SHADOW.search(git(repo, "ls-tree", "-r", "--name-only", pr["head"]))
            and not holds(repo, pr["head"], KEY_SHAPE))


def holds(repo, rev, pattern):
    done = subprocess.run(["git", "-C", str(repo), "grep", "-qaE", pattern, rev], capture_output=True)
    if done.returncode > 1:
        raise RuntimeError(f"git grep failed: {done.stderr.decode(errors='replace').strip()[:200]}")
    return done.returncode == 0


def written(repo, rev, path, commits):
    """How many lines of a file at REV the commits wrote."""
    text = git(repo, "blame", "-w", "--porcelain", rev, "--", path)
    return sum(1 for m in re.finditer(r"^([0-9a-f]{40}) \d+ \d+", text, re.M) if m[1] in commits)


def stands(repo, pr, language):
    """Whether every source line the pull request wrote is still there at the end of the history."""
    commits, names = set(pr["commits"]), git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=d",
                                             pr["base"], pr["head"]).splitlines()
    try:
        return all(written(repo, pr["head"], path, commits) == written(repo, "HEAD", path, commits)
                   for path in names if is_source(path, language))
    except RuntimeError:
        return False           # a file it wrote is gone or renamed


def clean_ones(repo, name, prs, start, limit, language):
    """The project's clean pull requests, asked in the seeded order until PER_REPO are found."""
    said = git(repo, "log", "--format=%H%x1f%B%x1e", "HEAD").split("\x1e")
    named = {}
    for record in said:
        sha, _, text = record.strip().partition("\x1f")
        for number in re.findall(r"(?:#|/pull/|/issues/)(\d+)\b", text):
            named.setdefault(int(number), set()).add(sha)
    out = []
    for pr in sorted(prs, key=lambda p: rank(dict(id=case_id(name, p["pr"])))):
        own = {*pr["commits"], pr["landing"]}
        if (len(out) < plan.PER_REPO and start <= pr["landed"] <= limit and not NOT_FIX.search(pr["title"])
                and named.get(pr["pr"], set()) <= own and stands(repo, pr, language) and fits(repo, pr, language)):
            out.append(pr)
    return out


def mine(repo, name, language, now):
    """(bug candidates, clean candidates) of one clone."""
    start = window_start()
    if not whole(repo, start):
        raise RuntimeError("the clone's history begins inside the window")
    prs = landed_prs(repo)
    wrote = {commit: pr for pr in prs for commit in pr["commits"]}
    bugs = {}
    for fix in prs:
        if fix["landed"] < start or NOT_FIX.search(fix["title"]) or not FIX.search(fix["title"]):
            continue
        files = {p: r for p, (r, _) in changed(repo, fix["base"], fix["head"], language).items() if r}
        lines = [hit for path, ranges in files.items() for hit in blamed(repo, fix["base"], path, ranges)]
        owners = Counter(wrote[c]["pr"] for c, *_ in lines if c in wrote and wrote[c]["pr"] != fix["pr"])
        if not owners or len(lines) > plan.FIX_REMOVED_MAX or len(files) > plan.FIX_FILES_MAX:
            continue
        number, count = owners.most_common(1)[0]
        origin = next(p for p in prs if p["pr"] == number)
        if count * 2 <= len(lines) or not start <= origin["landed"] < fix["landed"] or number in bugs:
            continue
        if not fits(repo, origin, language):
            continue
        spots = lines_at_head(repo, origin["head"], [x for x in lines if x[0] in origin["commits"]])
        if spots:
            bugs[number] = case(name, language, "bug", origin, fix=dict(
                pr=fix["pr"], title=fix["title"], base=fix["base"], head=fix["head"], landed=day(fix["landed"])),
                lines=spots)
    limit = now - timedelta(days=plan.CLEAN_AGE_DAYS)
    clean = clean_ones(repo, name, [p for p in prs if p["pr"] not in bugs], start, limit.timestamp(), language)
    return list(bugs.values()), [case(name, language, "clean", pr) for pr in clean]


def case_id(name, number):
    return f"{name.replace('/', '__')}-{number}"


def case(name, language, kind, pr, **more):
    return dict(id=case_id(name, pr["pr"]), repo=name, language=language, kind=kind, pr=pr["pr"],
                title=pr["title"], base=pr["base"], head=pr["head"], landed=day(pr["landed"]), **more)


def rank(item):
    """The seeded order: a hash of the seed and the case's id, so nobody picks it and anyone can check it."""
    return hashlib.sha256(f"{plan.SEED}:{item['id']}".encode()).hexdigest()


def frame(path):
    rows = [line.split() for line in pathlib.Path(path).read_text().splitlines()]
    return [(row[0], row[1]) for row in rows if row and not row[0].startswith("#")]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("repos")
    ap.add_argument("clones")
    ap.add_argument("--out", required=True)
    ap.add_argument("--at-once", type=int, default=1, help="projects read side by side; the result is the same")
    args = ap.parse_args(argv)
    now, found, missing = datetime.now(timezone.utc), [], []

    def one(row):
        language, name = row
        try:
            bugs, clean = mine(pathlib.Path(args.clones) / f"{name.replace('/', '__')}.git", name, language, now)
        except (RuntimeError, OSError) as err:
            missing.append(name)
            print(f"{name}: not read ({err})", file=sys.stderr, flush=True)
            return []
        print(f"{name}: {len(bugs)} bug candidates, {len(clean)} clean", flush=True)
        return bugs + clean

    with ThreadPoolExecutor(args.at_once) as pool:
        for cases in pool.map(one, frame(args.repos)):
            found += cases
    found.sort(key=rank)
    pathlib.Path(args.out).write_text("".join(json.dumps(c, sort_keys=True) + "\n" for c in found))
    kinds = Counter(c["kind"] for c in found)
    print(f"total: {kinds['bug']} bug candidates, {kinds['clean']} clean, {len(missing)} projects not read")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
