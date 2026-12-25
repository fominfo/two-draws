"""Run the registered order, batch by batch, until the week's reading or the order ends it.

    python -m two_draws.run TASKS_DIR OUT_DIR --week-cmd CMD --until TIME
                            [--window-cmd CMD] [--cases N] [--batch N] [--ramp 2,4,8] [--share S]

Before every batch CMD prints the subscription week's percentage. The reviews stop at the registered percentage, or
when one more case would pass it, or at TIME, before which the week must not turn over (a new week reads near zero);
never on a result, which nothing here reads. A void review is run once more where it fits. After every job the
credential scan reads all that was written: a hit stops the run at once. Before every batch --window-cmd prints the five-hour window's
percentage and its reset, in seconds since 1970; a batch that would not fit waits for the reset.
OUT_DIR/state.json lets a stopped run go on,
inside a batch too: the reviews it has are kept. After a credential hit, look first, then move that trial's folder out
of OUT_DIR: the review is then missing, and is run again. OUT_DIR/summary ends in one line that starts DONE, STOPPED or FAILED.
"""
import argparse
import json
import math
import os
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone

from . import adapter, plan, scan, void

ROOT = pathlib.Path(__file__).resolve().parent.parent


def moment(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError("give the time with its offset, as 2026-12-24T22:00+00:00")
    return value


class Stop(Exception):
    """Why the reviews end; `word` heads the summary's last line."""

    def __init__(self, word, why):
        super().__init__(why)
        self.word = word


def week(cmd, tries=3, wait=60):
    """The week's percentage, or Stop: a week that does not read is never taken for room."""
    for attempt in range(tries):
        try:
            done = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            done = None
        if done and not done.returncode and re.fullmatch(r"\s*\d+(\.\d+)?\s*", done.stdout):
            value = float(done.stdout)
            if value <= 100:
                return value
        if attempt + 1 < tries:
            time.sleep(wait)
    raise Stop("STOPPED", "the week did not read")


def window(cmd, tries=3, wait=60):
    """(the five-hour window's percentage, its reset), or Stop: one that does not read is never taken for room."""
    for attempt in range(tries):
        try:
            done = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            done = None
        if done and not done.returncode and re.fullmatch(r"\s*\d+(\.\d+)?\s+\d+(\.\d+)?\s*", done.stdout):
            used, resets = map(float, done.stdout.split())
            return used, resets
        if attempt + 1 < tries:
            time.sleep(wait)
    raise Stop("STOPPED", "the five-hour window did not read")


def room(now, share, left, batch):
    """How many cases the next batch may hold; SHARE is the points of the week one case takes."""
    if now >= plan.STOP_PERCENT:
        return 0
    return max(0, min(batch, left, math.floor((plan.STOP_PERCENT - now) / share + 1e-9)))


def job(name, jobs, tasks, names, arms, samples, parallel):
    """A Harbor job: run by run, task by task, the arms one after another, so no arm is grouped."""
    return dict(
        job_name=name, jobs_dir=str(jobs), n_samples=samples, n_concurrent_trials=parallel, quiet=True,
        environment=dict(type="podman", kwargs=dict(auto_mounting=False)), verifier=dict(disable=True),
        retry=dict(max_retries=0),
        agents=[dict(import_path="two_draws.agent:Reviewer", model_name=f"anthropic/{m}",
                     kwargs=dict(version=plan.CLAUDE_CODE, level=level)) for m, level in arms],
        tasks=[dict(path=str(pathlib.Path(tasks) / n)) for n in names])


def grouped(short):
    """The fewest cross products that hold exactly the missing reviews: [(tasks, arms, samples)]."""
    out = {}
    for count in sorted(set(short.values())):
        by_task = {}
        for (name, arm), n in short.items():
            if n == count:
                by_task.setdefault(name, []).append(arm)
        for name, arms in by_task.items():
            out.setdefault((count, tuple(arms)), []).append(name)
    return [(names, list(arms), count) for (count, arms), names in out.items()]


class Run:
    def __init__(self, args):
        self.args, self.out = args, pathlib.Path(args.out).resolve()
        for name in ("jobs", "reviews"):
            (self.out / name).mkdir(parents=True, exist_ok=True)
        self.tasks = pathlib.Path(args.tasks).resolve()
        self.manifest = json.loads((self.tasks / "manifest.json").read_text())[:args.cases]
        self.file = self.out / "state.json"
        self.state = json.loads(self.file.read_text()) if self.file.exists() else dict(done=0, open=None, batches=[])
        self.ramp = [int(n) for n in args.ramp.split(",")]
        # Harbor passes the credential through a temporary file: keep that in memory, and scan it with the rest
        shared = pathlib.Path("/dev/shm")
        self.tmp = tempfile.TemporaryDirectory(prefix="two-draws-", dir=shared if shared.is_dir() else None)

    def save(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1) + "\n")
        tmp.replace(self.file)

    def share(self):
        """The points of the week one case takes: the dearest batch so far, one point added for the reading's rounding.
        A batch the reading did not move, or a week that turned over, measured nothing."""
        seen = [(b["spent"] + 1) / len(b["cases"]) for b in self.state["batches"] if b["spent"] > 0]
        return max(seen, default=self.args.share)

    def week(self):
        """The reading now, which also closes the last batch's account: late usage lands on the batch that made it."""
        now = week(self.args.week_cmd, wait=self.args.wait)
        last = self.state["batches"][-1] if self.state["batches"] else None
        if last and last["after"] is None:
            last["after"] = now
            last["spent"] += max(0, now - last["before"])
            self.save()
        return now

    def waited(self, cases):
        """Whether the run had to wait for the five-hour window: a review it cuts off is void, and most of a batch
        void ends the run. A window that has only just begun is as empty as one gets, so there nothing is waited for."""
        if not self.args.window_cmd:
            return False
        used, resets = window(self.args.window_cmd, wait=self.args.wait)
        need = cases * self.share() * plan.WINDOW_POINTS
        if used + need <= plan.WINDOW_PERCENT or used < 5:
            return False
        ahead = resets - time.time()
        print(f"the five-hour window reads {used:g} %: waiting {max(0, ahead) / 60:.0f} min for its reset", flush=True)
        # In short steps, so that the set time is met; a reset already past is read again after a step.
        time.sleep(min(max(ahead, 0) + self.args.wait, 10 * self.args.wait))
        return True

    def pause(self):
        """Close an open batch's account at a stop, so that nobody else's use meanwhile is charged to it. Where the
        week does not read, the account stays open and the batch is taken to have cost it all."""
        this = self.state["open"]
        if this and this["before"] is not None:
            try:
                this["spent"] += max(0, week(self.args.week_cmd, tries=1) - this["before"])
                this["before"] = None
                self.save()
            except Stop:
                pass

    def late(self):
        return datetime.now(timezone.utc) >= self.args.until

    def spare(self, reviews):
        """Whether this many more reviews fit under the stop, read now."""
        points = reviews * self.share() / plan.reviews_per_case()
        return not self.late() and week(self.args.week_cmd, wait=self.args.wait) + points <= plan.STOP_PERCENT

    def scanned(self):
        found, _ = scan.scan([self.out, self.tmp.name], os.environ.get(scan.VARIABLE))
        hits = [hit for hit in found if hit[1] != scan.PACKED]      # an archive blocks publishing, not the run
        if hits:
            raise Stop("FAILED", f"the credential scan hit {len(hits)} times, first {hits[0][0]}: {hits[0][1]}")

    def idle(self):
        """Refuse to start beside containers an earlier, killed run left: they still spend."""
        done = subprocess.run([self.args.engine, "ps", "--format", "{{.Names}}"], capture_output=True, text=True)
        up = [name for name in done.stdout.split() if re.match(r"c\d{3}__", name)]
        if done.returncode or up:
            raise Stop("STOPPED", f"containers of an earlier batch are still up: {len(up)}" if up else
                       "the container engine did not answer")
        without = [c["task"] for c in self.manifest[self.state["done"]:]
                   if subprocess.run([self.args.engine, "image", "exists", adapter.image(c["task"])],
                                     capture_output=True).returncode]
        if without:
            raise Stop("STOPPED", f"{len(without)} cases have no image, first {without[0]}")

    def harbor(self, config):
        """Start one job and wait for it. The credential reaches Harbor through this process's environment alone."""
        path = self.out / f"{config['job_name']}.json"
        path.write_text(json.dumps(config, indent=1) + "\n")
        env = {**os.environ, "CLAUDE_FORCE_OAUTH": "1", "PYTHONPATH": str(ROOT), "HARBOR_TELEMETRY": "0",
               "TMPDIR": self.tmp.name}
        with (self.out / f"{config['job_name']}.log").open("w") as log:
            child = subprocess.Popen([*self.args.harbor, "run", "-c", str(path)], stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=log, env=env)
            try:
                child.wait()
            except BaseException:      # Harbor takes its containers down on SIGTERM, most of them
                child.terminate()
                try:
                    child.wait(self.args.grace)
                except subprocess.TimeoutExpired:
                    child.kill()
                self.sweep(self.out / "jobs" / config["job_name"])
                raise

    def sweep(self, folder):
        """Remove what a stopped job left up. A trial caught while it starts outlives Harbor, and would spend on.
        Only containers named after this job's own trial folders are touched."""
        ours = tuple(f"{p.name.lower()}__env-" for p in folder.glob("c[0-9]*") if p.is_dir())
        for pause in (0, self.args.settle):         # twice: a start still under way adds one after the first look
            time.sleep(pause)
            listed = subprocess.run([self.args.engine, "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True)
            left = [name for name in listed.stdout.split() if ours and name.startswith(ours)]
            if left:
                subprocess.run([self.args.engine, "rm", "-f", "--depend", *left], capture_output=True)

    def batch(self, now, size):
        """Run a batch, or what is missing of the one a stopped run left open, and close it."""
        going_on = self.state["open"] is not None
        if not going_on:
            done, count = self.state["done"], len(self.state["batches"])
            self.state["open"] = dict(batch=f"b{count + 1:03d}", before=now, spent=0, jobs=0,
                                      cases=[c["case"] for c in self.manifest[done:done + size]],
                                      parallel=self.ramp[min(count, len(self.ramp) - 1)])
            self.save()
        this = self.state["open"]
        if this["before"] is None:
            this["before"] = now
            self.save()
        label, began = this["batch"], time.time()
        names = [c["task"] for c in self.manifest if c["case"] in this["cases"]]
        want = {(n, arm): plan.RUNS for n in names for arm in plan.ARMS}
        for again in (False, True):
            rows, short = self.standing(label, want)
            missing = sum(short.values())
            if not missing:
                break
            if again and missing * 2 > sum(want.values()):
                reasons = Counter(r["void"] for r in rows if r["void"]).most_common(1)
                raise Stop("FAILED", f"{missing} of {sum(want.values())} reviews of {label} are void: "
                                     f"{reasons[0][0] if reasons else 'no trial was written'}")
            if (again or going_on) and not self.spare(missing):
                if again:
                    break      # what is missing is recorded as lost
                raise Stop("STOPPED", f"{missing} reviews of {label} are owed and do not fit")
            for tasks, arms, samples in grouped(short):
                this["jobs"] += 1
                self.save()
                self.harbor(job(f"{label}-{this['jobs']}", self.out / "jobs", self.tasks, tasks, arms, samples,
                                this["parallel"]))
                self.scanned()
        rows, short = self.standing(label, want)
        (self.out / "reviews" / f"{label}.jsonl").write_text(
            "".join(json.dumps(dict(r, batch=label), sort_keys=True) + "\n" for r in rows))
        self.state["done"] += len(this["cases"])
        self.state["batches"].append(dict(this, after=None, void=sum(1 for r in rows if r["void"]),
                                          lost=sum(short.values()), wall_minutes=round((time.time() - began) / 60, 1)))
        self.state["open"] = None
        self.save()

    def standing(self, label, want):
        """(every trial the batch's jobs wrote, the reviews still missing)."""
        rows = [row for folder in sorted((self.out / "jobs").glob(f"{label}-*")) for row in void.reviews(folder)]
        good = Counter((r["task"], (r["model"], r["level"])) for r in rows if not r["void"])
        return rows, {key: count - good[key] for key, count in want.items() if good[key] < count}

    def go(self):
        self.idle()
        self.scanned()         # a hit stands until somebody has looked at it, a restart included
        while left := len(self.manifest) - self.state["done"]:
            if self.late():
                raise Stop("STOPPED", f"the set time came, {self.state['done']} of {len(self.manifest)} cases ran")
            now = self.week()
            size = room(now, self.share(), left, self.args.batch)
            if not size and not self.state["open"]:
                raise Stop("STOPPED", f"the week reads {now:g} %, {self.state['done']} of {len(self.manifest)} cases ran")
            if self.waited(len(self.state["open"]["cases"]) if self.state["open"] else size):
                continue
            self.batch(now, size)
        self.week()
        return f"{self.state['done']} cases ran, the order ended"

    def report(self, word, why):
        rows = [json.loads(line) for path in sorted((self.out / "reviews").glob("*.jsonl"))
                for line in path.read_text().splitlines()]
        lines = [f"{b['batch']}: {len(b['cases'])} cases, {b['parallel']} at once, {b['wall_minutes']} min, "
                 f"{'unread' if b['after'] is None else format(b['spent'], 'g')} points of the week, "
                 f"{b['void']} void, {b['lost']} lost" for b in self.state["batches"]]
        for model, level in plan.ARMS:
            arm = [r for r in rows if (r["model"], r["level"]) == (model, level) and not r["void"]]
            if arm:
                cost, mins = ([r[k] for r in arm if r[k] is not None] for k in ("cost", "minutes"))
                lines.append(f"{model} {level}: {len(arm)} reviews, "
                             f"mean ${sum(cost) / max(1, len(cost)):.2f} list, "
                             f"{sum(mins) / max(1, len(mins)):.1f} min")
        lines.append(f"a case is taken to use {self.share():.2f} points of the week")
        (self.out / "summary").write_text("\n".join([*lines, f"{word} {why}"]) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("tasks")
    ap.add_argument("out")
    ap.add_argument("--week-cmd", required=True, help="a shell command that prints the week's percentage")
    ap.add_argument("--window-cmd", help="a shell command that prints the five-hour window's percentage and its reset")
    ap.add_argument("--until", type=moment, required=True, help="no batch starts after this time, its offset given")
    ap.add_argument("--cases", type=int, default=None, help="only the first N of the order (the smoke: 3)")
    ap.add_argument("--batch", type=int, default=plan.BATCH_CASES)
    ap.add_argument("--ramp", default=str(plan.PARALLEL), help="reviews at once, batch by batch; the last one stays")
    ap.add_argument("--share", type=float, default=plan.CASE_SHARE,
                    help="the week's points one case takes, until a batch has measured it")
    ap.add_argument("--wait", type=float, default=60, help="seconds between two tries at the week")
    ap.add_argument("--harbor", type=lambda s: s.split(), default=["harbor"])
    ap.add_argument("--engine", default="podman")
    ap.add_argument("--settle", type=float, default=5, help="seconds between two looks for containers left up")
    ap.add_argument("--grace", type=float, default=120, help="seconds Harbor has to clean up when this is stopped")
    args = ap.parse_args(argv)
    if not os.environ.get(scan.VARIABLE):
        print(f"{scan.VARIABLE} is not set: there is nothing to run on, and nothing to scan for", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))      # so that a stopped unit still cleans up
    run = Run(args)
    try:
        word, why = "DONE", run.go()
    except Stop as stop:
        word, why = stop.word, str(stop)
        run.pause()
    except BaseException as err:  # the summary's last line is what a waiting reader takes, whatever broke
        run.report("FAILED", f"{type(err).__name__}: {err}")
        raise
    finally:
        run.tmp.cleanup()
    run.report(word, why)
    print(f"{word} {why}")
    return 1 if word == "FAILED" else 0


if __name__ == "__main__":
    sys.exit(main())
