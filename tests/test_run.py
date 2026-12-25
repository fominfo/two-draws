import base64
import contextlib
import gzip
import io
import json
import lzma
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from unittest import mock

from two_draws import plan, run, scan, void

FAKE = "made-up-" + "credential-" + "0123456789"
# A stand-in for Harbor: it writes the trials a job asks for, and does what the file `mode` beside the jobs says.
HARBOR = '''
import json, pathlib, sys
job = json.loads(pathlib.Path(sys.argv[3]).read_text())
jobs = pathlib.Path(job["jobs_dir"]); mode = (jobs.parent / "mode").read_text() if (jobs.parent / "mode").exists() else ""
weekfile = jobs.parent / "week"
n = 0
for s in range(job["n_samples"]):
    for t in job["tasks"]:
        for a in job["agents"]:
            n += 1
            model = a["model_name"].split("/")[1]
            d = jobs / job["job_name"] / f"t{n}"; (d / "agent").mkdir(parents=True)
            (d / "result.json").write_text(json.dumps({"config": {"agent": a, "task": t}, "agent_execution":
                {"started_at": "2026-12-22T10:00:00Z", "finished_at": "2026-12-22T10:03:00Z"}}))
            first = job["job_name"].endswith("-1")
            bad = {"void1": first and n == 1, "allvoid": True, "void29": first and n <= 29, "half": first and n > 7}
            said = "claude-other" if bad.get(mode) else model
            rows = [{"type": "system", "subtype": "init", "claude_code_version": a["kwargs"]["version"]},
                    {"type": "assistant", "message": {"model": said, "content": [{"type": "tool_use"}]}},
                    {"type": "system", "subtype": "task_notification", "summary": "/code-review", "status": "completed"},
                    {"type": "result", "subtype": "success", "result": "one finding", "total_cost_usd": 1.0,
                     "local_command": "code_review"}]
            if mode == "leak" and n == 2: rows.append({"type": "x", "text": "MADEUP"})
            (d / "agent" / "claude-code.txt").write_text("\\n".join(map(json.dumps, rows)))
            (d / "agent" / "sessions").mkdir()
            (d / "agent" / "sessions" / "s.jsonl").write_text(json.dumps({"effort": a["kwargs"]["level"]}))
cases = len(job["tasks"])
if job["n_samples"] == 2 and len(job["agents"]) == 6:
    weekfile.write_text(str(float(weekfile.read_text()) + 2 * cases))
'''.replace("MADEUP", FAKE)


class Loop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.out = self.tmp / "out"
        self.out.mkdir()
        (self.tmp / "tasks").mkdir()
        (self.tmp / "tasks" / "manifest.json").write_text(json.dumps(
            [dict(case=f"k{n}", task=f"c{n:03d}") for n in range(1, 13)]))
        (self.tmp / "harbor.py").write_text(HARBOR)

    def go(self, week, *more, mode="", cmd=None, until="2999-01-01T00:00+00:00", engine="echo"):
        (self.out / "week").write_text(str(week))
        (self.out / "mode").write_text(mode)
        argv = [str(self.tmp / "tasks"), str(self.out), "--week-cmd", cmd or f"cat {self.out}/week", "--wait", "0",
                "--until", until,
                "--harbor", f"{sys.executable} {self.tmp}/harbor.py", "--engine", engine, *more]
        with mock.patch.dict(os.environ, {scan.VARIABLE: FAKE}), contextlib.redirect_stdout(io.StringIO()):
            code = run.main(argv)
        return code, (self.out / "summary").read_text().splitlines()[-1]

    def state(self):
        return json.loads((self.out / "state.json").read_text())

    def windowed(self, *readings):
        """A window command that prints the readings one by one, the last one for good."""
        file = self.tmp / "window"
        file.write_text("\n".join(readings) + "\n")
        return ("--window-cmd", f"{sys.executable} -c \"import pathlib; p = pathlib.Path('{file}'); "
                                f"r = p.read_text().split(chr(10)); print(r[0]); "
                                f"p.write_text(chr(10).join(r[1:] if len(r) > 2 else r))\"")

    def test_a_full_window_is_waited_for(self):
        self.assertEqual(self.go(10, *self.windowed("95 0", "95 0", "3 0")), (0, "DONE 12 cases ran, the order ended"))
        self.assertEqual((self.tmp / "window").read_text().split(), ["3", "0"])      # both full readings were waited out
        self.assertEqual([(b["before"], b["spent"]) for b in self.state()["batches"]], [(10, 10), (20, 10), (30, 4)])

    def test_a_batch_that_would_overrun_the_window_waits(self):
        # 5 cases at 2.3 points of the week each take 29.9 of the window: 60 has room for them, 61 has not
        self.go(10, "--cases", "5", *self.windowed("61 0", "60 0", "77 0"))
        self.assertEqual((self.tmp / "window").read_text().split(), ["77", "0"])

    def test_the_set_time_ends_a_wait(self):
        soon = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
        code, last = self.go(10, *self.windowed("95 0"), until=soon)
        self.assertEqual((code, last), (0, "STOPPED the set time came, 0 of 12 cases ran"))

    def test_a_window_that_does_not_read_is_no_room(self):
        self.assertEqual(self.go(10, "--window-cmd", "echo None 0"), (0, "STOPPED the five-hour window did not read"))

    def test_the_order_ends(self):
        self.assertEqual(self.go(10), (0, "DONE 12 cases ran, the order ended"))
        self.assertEqual([len(b["cases"]) for b in self.state()["batches"]], [5, 5, 2])
        self.assertEqual(self.rows(), 12 * plan.reviews_per_case())
        self.assertEqual([(b["before"], b["spent"]) for b in self.state()["batches"]], [(10, 10), (20, 10), (30, 4)])

    def test_the_stop_never_passes_ninety_and_a_later_run_goes_on(self):
        code, last = self.go(75)                       # 5 cases take 10 points, then 2 more fit under 90
        self.assertEqual((code, last), (0, "STOPPED the week reads 89 %, 7 of 12 cases ran"))
        self.assertEqual(self.go(20)[1], "DONE 12 cases ran, the order ended")
        self.assertEqual([c for b in self.state()["batches"] for c in b["cases"]], [f"k{n}" for n in range(1, 13)])

    def test_at_ninety_nothing_starts(self):
        self.assertEqual(self.go(90)[1], "STOPPED the week reads 90 %, 0 of 12 cases ran")
        self.assertEqual(list((self.out / "jobs").iterdir()), [])

    def test_an_unread_week_starts_nothing(self):
        for cmd in ("echo unknown", "exit 3", "echo 12; exit 1", "echo 140"):
            self.assertEqual(self.go(10, cmd=cmd)[1], "STOPPED the week did not read", cmd)
        self.assertEqual(list((self.out / "jobs").iterdir()), [])

    def test_nothing_starts_after_the_set_time(self):
        self.assertEqual(self.go(10, until="2026-01-01T00:00-08:00")[1],
                         "STOPPED the set time came, 0 of 12 cases ran")
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.go(10, until="2999-01-01T00:00")

    def test_a_week_lost_after_a_batch_repeats_nothing(self):
        once = f"test -e {self.out}/read && exit 1; touch {self.out}/read; cat {self.out}/week"
        self.assertEqual(self.go(10, "--cases", "5", cmd=once)[1], "STOPPED the week did not read")
        self.assertEqual((self.state()["done"], self.rows()), (5, 60))
        self.assertEqual(self.go(20, "--cases", "5")[1], "DONE 5 cases ran, the order ended")
        self.assertEqual((len(self.state()["batches"]), self.rows()), (1, 60))

    def test_a_stop_inside_a_batch_keeps_its_good_reviews(self):
        self.assertIn("FAILED 53 of 60 reviews of b001 are void", self.go(10, mode="half")[1])
        self.assertEqual(self.state()["open"]["batch"], "b001")
        self.go(20, "--cases", "5")
        self.assertEqual((self.state()["done"], self.state()["batches"][0]["lost"]), (5, 0))
        bought = [json.loads(p.read_text()) for p in self.out.glob("b001-[2-9].json")]
        self.assertEqual(sum(len(j["tasks"]) * len(j["agents"]) * j["n_samples"] for j in bought), 53)

    def test_reruns_stay_under_the_stop(self):
        self.assertEqual(self.go(79, "--share", "2", "--cases", "5", mode="void29")[1],
                         "DONE 5 cases ran, the order ended")          # 89 after the batch: 29 more do not fit
        self.assertEqual(self.state()["batches"][0]["lost"], 29)
        self.assertEqual(len(list((self.out / "jobs").iterdir())), 1)

    def test_missing_reviews_become_few_jobs(self):
        short = {(t, m): 1 for t in "abc" for m in "xy"} | {("d", "x"): 2}
        self.assertEqual(run.grouped(short), [(["a", "b", "c"], ["x", "y"], 1), (["d"], ["x"], 2)])

    def test_a_case_without_its_image_stops_the_start(self):
        engine = self.tmp / "engine"
        engine.write_text("#!/bin/sh\ncase $3 in *c002) exit 1 ;; esac\n")
        engine.chmod(0o755)
        self.assertIn("STOPPED 1 cases have no image, first c002", self.go(10, engine=str(engine))[1])
        self.assertFalse((self.out / "state.json").exists())

    def test_containers_left_up_stop_the_start(self):
        engine = self.tmp / "engine"
        engine.write_text("#!/bin/sh\necho c001__abc-main-1\n")
        engine.chmod(0o755)
        self.assertIn("STOPPED containers of an earlier batch are still up", self.go(10, engine=str(engine))[1])

    def rows(self):
        return sum(len(p.read_text().splitlines()) for p in (self.out / "reviews").iterdir())

    def test_an_unmeasured_share_is_not_unlimited(self):
        self.assertEqual(self.go(89)[1], "STOPPED the week reads 89 %, 0 of 12 cases ran")
        still = "cat " + str(self.out / "still")
        (self.out / "still").write_text("87")
        self.go(87, "--cases", "2", cmd=still)       # a reading that does not move measures nothing
        self.assertEqual([len(b["cases"]) for b in self.state()["batches"]], [1, 1])
        self.assertIn(f"{plan.CASE_SHARE:.2f} points", (self.out / "summary").read_text())

    def test_room(self):
        self.assertEqual(run.room(12, plan.CASE_SHARE, 60, 5), 5)
        self.assertEqual(run.room(80, 2.0, 60, 5), 5)
        self.assertEqual(run.room(85, 2.0, 60, 5), 2)
        self.assertEqual(run.room(89, 2.0, 60, 5), 0)
        self.assertEqual(run.room(12, 2.0, 1, 5), 1)

    def test_a_leak_stops_the_run(self):
        code, last = self.go(10, mode="leak")
        self.assertEqual(code, 1)
        self.assertTrue(last.startswith("FAILED the credential scan hit 1 times"), last)
        self.assertNotIn(FAKE, (self.out / "summary").read_text())
        self.assertEqual(self.state()["done"], 0)
        self.assertTrue(self.go(10)[1].startswith("FAILED the credential scan hit"))       # a restart does not pass it
        self.assertEqual((self.state()["done"], self.state()["open"]["jobs"]), (0, 1))
        (self.out / "jobs" / "b001-1" / "t2").rename(self.tmp / "looked-at")
        self.assertEqual(self.go(20, "--cases", "5")[1], "DONE 5 cases ran, the order ended")
        self.assertEqual((self.rows(), self.state()["batches"][0]["lost"]), (60, 0))

    def test_a_pause_is_not_charged_to_the_batch(self):
        self.go(10, mode="half")                            # takes 10 points, then stops
        self.go(60, "--cases", "5")                         # others used 40 meanwhile
        self.assertEqual(self.state()["batches"][0]["spent"], 16)    # 10 and the 6 of what it still owed

    def test_a_stopped_runner_lets_harbor_clean_up(self):
        (self.tmp / "slow.py").write_text(
            "import pathlib, signal, sys, time\nhere = pathlib.Path(sys.argv[0]).parent\n"
            "(here / 'out/jobs/b001-1/c001__AbC').mkdir(parents=True)\n"
            "def end(*_):\n    time.sleep(0.3); (here / 'cleaned').touch(); sys.exit(1)\n"
            "signal.signal(signal.SIGTERM, end); (here / 'up').touch(); time.sleep(30)\n")
        (self.out / "week").write_text("10")
        engine = self.tmp / "engine"       # another job's container, and ours, up once Harbor has started
        engine.write_text(f"#!/bin/sh\necho \"$@\" >> {self.tmp}/asked\n[ $1 = ps ] && echo c002_other-main-1 | tr -d 0-9"
                          f"\n[ -e {self.tmp}/up ] && echo c001__abc__env-main-1\nexit 0\n")
        engine.chmod(0o755)
        runner = subprocess.Popen(
            [sys.executable, "-m", "two_draws.run", str(self.tmp / "tasks"), str(self.out), "--week-cmd",
             f"cat {self.out}/week", "--until", "2999-01-01T00:00Z", "--engine", str(engine), "--settle", "0", "--harbor",
             f"{sys.executable} {self.tmp}/slow.py"], cwd=run.ROOT, env={**os.environ, scan.VARIABLE: FAKE},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if (self.tmp / "up").exists():
                break
            time.sleep(0.1)
        runner.terminate()
        self.assertEqual(runner.wait(20), 143)
        self.assertTrue((self.tmp / "cleaned").exists())
        removed = {line for line in (self.tmp / "asked").read_text().splitlines() if line.startswith("rm")}
        self.assertEqual(removed, {"rm -f --depend c001__abc__env-main-1"})
        self.assertIn("FAILED SystemExit", (self.out / "summary").read_text())

    def test_a_void_review_runs_once_more(self):
        self.go(10, "--cases", "1", mode="void1")
        batch = self.state()["batches"][0]
        self.assertEqual((batch["void"], batch["lost"]), (1, 0))
        self.assertTrue((self.out / "jobs" / "b001-2").is_dir())

    def test_a_batch_mostly_void_stops_the_run(self):
        self.assertIn("FAILED 60 of 60 reviews of b001 are void: answered by claude-other", self.go(10, mode="allvoid")[1])

    def test_the_ramp(self):
        self.go(10, "--cases", "4", "--batch", "1", "--ramp", "2,4,8")
        self.assertEqual([b["parallel"] for b in self.state()["batches"]], [2, 4, 8, 8])

    def test_no_credential_no_run(self):
        with mock.patch.dict(os.environ), contextlib.redirect_stderr(io.StringIO()):
            os.environ.pop(scan.VARIABLE, None)
            self.assertEqual(run.main(["x", "y", "--week-cmd", "echo 1", "--until", "2999-01-01T00:00Z"]), 2)

    def test_a_job_interleaves_the_arms(self):
        made = run.job("j", "jobs", "tasks", ["c001", "c002"], plan.ARMS, 2, 8)
        self.assertEqual([a["model_name"] for a in made["agents"]], [f"anthropic/{m}" for m, _ in plan.ARMS])
        self.assertEqual([a["kwargs"]["level"] for a in made["agents"]], [level for _, level in plan.ARMS])
        self.assertEqual((made["n_samples"], made["retry"]["max_retries"]), (2, 0))


class Void(unittest.TestCase):
    def row(self, version=plan.CLAUDE_CODE, model="m", said=("m",), tool=True, status="completed", effort="high",
            **end):
        with tempfile.TemporaryDirectory() as tmp:
            trial = pathlib.Path(tmp)
            (trial / "agent").mkdir()
            (trial / "result.json").write_text(json.dumps(
                {"config": {"agent": {"model_name": f"anthropic/{model}", "kwargs": {"level": "high"}},
                            "task": {"path": "t/c001"}}}))
            block = [{"type": "tool_use"}] if tool else []
            rows = [{"type": "system", "subtype": "init", "claude_code_version": version},
                    *({"type": "assistant", "message": {"model": s, "content": block}} for s in said),
                    {"type": "system", "subtype": "task_notification", "summary": "/code-review", "status": status},
                    {"type": "result", "subtype": "success", "result": "text", "local_command": "code_review", **end}]
            (trial / "agent" / "claude-code.txt").write_text("\n".join(map(json.dumps, rows)) + "\nnot json\n")
            (trial / "agent" / "sessions" / "p").mkdir(parents=True)
            (trial / "agent" / "sessions" / "p" / "s.jsonl").write_text(json.dumps({"type": "assistant", "effort": effort}))
            return void.review(trial)["void"]

    def test_reasons(self):
        self.assertIsNone(self.row())
        self.assertEqual(self.row(version="2.0.0"), "Claude Code 2.0.0")
        self.assertEqual(self.row(effort="xhigh"), "ran at xhigh")
        self.assertEqual(self.row(effort=None), "ran at no recorded effort")
        self.assertEqual(self.row(said=("m", "n")), "answered by m, n")
        self.assertIn("did not run", self.row(tool=False))
        self.assertIn("ended success", self.row(is_error=True))
        self.assertEqual(self.row(result=" "), "an empty answer")
        self.assertEqual(self.row(said=("<synthetic>",)), "answered by no model")
        self.assertEqual(self.row(status="failed"), "the review ended failed")     # the closing event says success
        self.assertEqual(self.row(result="API Error: Request rejected (429)"), "an API error for an answer")
        self.assertEqual(self.row(local_command=None), "not the built-in command")


class Scan(unittest.TestCase):
    def test_spellings(self):
        value = FAKE + "/+x"
        raw = value.encode()
        texts = [raw, raw.hex().encode(), raw[::-1], b"a%2Fb " + value.replace("/", "%2F").replace("+", "%2B").encode(),
                 *(base64.b64encode(b"q" * n + raw + b"tail") for n in range(3)), b"sk-" + b"ant-" + b"abc"]
        for text in texts:
            with tempfile.TemporaryDirectory() as tmp:
                (pathlib.Path(tmp) / "f").write_bytes(b"before " + text + b" after")
                self.assertTrue(scan.scan([tmp], value)[0], text)

    def test_archives_and_shut_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            top = pathlib.Path(tmp)
            (top / "a.gz").write_bytes(gzip.compress(FAKE.encode()))
            with zipfile.ZipFile(top / "b.zip", "w", zipfile.ZIP_DEFLATED) as box:
                box.writestr("x", FAKE)
            (top / "c.xz").write_bytes(lzma.compress(b"text"))
            (top / "shut").mkdir(mode=0)
            found = {pathlib.Path(path).name: kind for path, kind in scan.scan([tmp], FAKE)[0]}
            (top / "shut").chmod(0o700)
            self.assertEqual(found, {"a.gz": "token", "b.zip": "token", "c.xz": scan.PACKED, "shut": "unreadable"})

    def test_clean_empty_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "f").write_text("a finding about a risk-antenna")
            self.assertEqual(scan.scan([tmp], FAKE), ([], 1))
            self.assertEqual(scan.scan([f"{tmp}/none"], FAKE)[0], [(f"{tmp}/none", "missing")])
