# Pre-registration

What this benchmark will run, measure and report, written down before the first scored review. A later change is a
new dated section at the end, with its reason; nothing above it is rewritten.

## The question

How much does one agentic code review differ from the next on the same pull request, and what do a larger model or a
higher effort level buy over simply running the review twice?

## The grid

Claude Code's `/code-review`, version 2.1.356, under three models at two levels, each twice:

| | `high` | `xhigh` |
| --- | --- | --- |
| `claude-opus-5-6` | 2 runs | 2 runs |
| `claude-sonnet-5-6` | 2 runs | 2 runs |
| `claude-fable-5-2` | 2 runs | 2 runs |

That is 12 reviews of each case. Every arm runs the same command:

```text
/code-review <level> --include-nits --include-pre-existing --max-findings all <base>...<head>
```

Below `max`, the command hides nits and older bugs under some models and not under others. Both flags are on for
every arm, so that the arms differ in the model and the level alone.

## The cases

- **Where from.** The public projects in `repos.txt`, fixed before any candidate was counted.
- **A bug case** is a pull request that landed on or after 2026-11-01 and whose bug a later pull request fixed before
  the corpus was frozen. The miner finds pairs by blaming the lines a fix removed. A pair becomes a case only when two
  models, Sonnet 5.6 and Fable 5.2, each say the fix repairs a defect that pull request introduced, and each quotes a
  line from both changes that a program then finds in them.
- **A clean case** landed in the same window, at least 21 days before the freeze. Every source line it wrote still
  stands at the freeze, and no later change names its number.
- **Why the window.** Two of the models list a training cutoff in October 2026 and one in June 2026, so none
  should have seen these pull requests or their fixes.
- **Left out**: a pull request whose project has its own command named `code-review`, which would run in the place of
  the one under test; one whose project holds text shaped like the vendor's keys, which the credential scan could not
  tell from a leak; and a project whose history does not read back past the window.
- **How many.** 52 bug cases and 8 clean ones, at most three of a kind from one project. With fewer than 30 bug cases
  the result is published as a pilot and called one. No older pull request fills a gap.
- **The order.** Candidates, then cases, are sorted by the SHA-256 of `two-draws/2026-12-22:<case id>`. Nobody picks.

The size limits on a fix and on a pull request are in `two_draws/plan.py`.

## The run

- Harbor 0.31.0 starts each review in its own container, on rootless Podman, with no host folder mounted (its output is copied out). The only
  host it can reach is `api.anthropic.com`. The repository inside ends at the pull request's head: no later commit, no
  remote, no tag.
- The arms of a case are interleaved, never run in blocks by model.
- **The stop.** The reviews run on a subscription's weekly allowance, which is read before every 5 cases. They end
  when the order ends, when the reading is 90 %, when one more case
  would pass it (2.3 points a case until a batch has measured it, then the
  dearest batch so far, one point added for the reading's rounding), or at a clock time set before the
  start so that no batch begins in the next week. No result is read to decide.
- **The pause.** The same allowance has a five-hour window, which is read before every batch too. A batch that would
  take it past 90 % waits for the window to reset, so that no review is cut off half-way. Waiting changes neither the
  order nor the stop.
- **A smoke test comes first**: the first three cases of the order, all their reviews. If it passes and nothing in the
  harness changes afterwards, those reviews count. If anything changes, they are thrown out unread and run again.
- **A void review** is one that another model answered, that ran another version of Claude Code or another command,
  that did not complete, that ended in an error, that used no tool or that returned nothing. It is run once more where it fits under the stop. What is still void is reported and left out. A batch of which
  more than half is void stops the run, and its missing reviews are run when the run goes on.
- Every file a review wrote is scanned for the account's credential before it leaves the host. A hit voids the review
  and stops the run.

## What is measured

- **Primary: recall.** A review catches a case when one of its findings names the bug the fix repaired. A finding is
  first matched by place: the right file, within 10 lines of the lines the fix changed. A blind judge, Opus 5.6, then
  says whether it describes the same defect. The judge sees pooled findings with no model, level or run named, among
  decoys that are known to be false. Fable 5.2 judges a fifth of them again, and the agreement is reported.
- **Run-to-run variation**: how often two runs of one arm disagree on whether a case is caught.
- **Two runs against one**: what the union of two runs of an arm catches, beside a larger model or a higher level at a
  like cost.
- **Findings on clean cases**, true and false as the judge reads them, and findings judged false on all cases.
- **Cost and time**: list price from token counts, and minutes a review.
- **Second reading**, on the `high` arms: a case counts as caught when more than half of its reviews catch it, which
  with two runs means both.

Differences between arms are paired by case, with 95 % intervals from resampling cases. With 52 bug cases a gap in
recall of about 0.16 is found four times in five, if the paired difference has a standard deviation of 0.40 a case. Smaller gaps are reported with their interval and not called a win.

## Known limits

- Bugs that were found and fixed within weeks are over-represented.
- A clean case may hold a bug nobody has mended yet, or one mended by adding lines alone. A finding there is judged on
  its merits, not counted as false because of the label.
- A model picks what counts as a bug case and a model of the same family judges. The quotes, the decoys and the second
  judge narrow that; they do not remove it.
- A project's own `CLAUDE.md` stays in its repository, as it would for its developers. Its hooks and servers do not run.
- The command's own instructions ship inside Claude Code and are known here only by its version.

## Change of 2026-12-25: the arms, the second allowance and the images

Made after the first smoke test and before any review was scored or any finding was judged. What the smoke showed, and
what this rests on, is cost, time and whether a review counted.

- **The arms.** Fable 5.2 runs at `medium` and `high`, no longer at `xhigh`. At `xhigh` one of its reviews cost $8.53 at
  list price, about half of what all the reviews of a case cost together, so fewer cases would have fitted under
  the stop. The grid is now, each cell run twice:

  | | `medium` | `high` | `xhigh` |
  | --- | --- | --- | --- |
  | `claude-opus-5-6` | | 2 runs | 2 runs |
  | `claude-sonnet-5-6` | | 2 runs | 2 runs |
  | `claude-fable-5-2` | 2 runs | 2 runs | |

  It is still 12 reviews of each case. The three models are compared with each other at `high` alone. What a higher
  level buys is read within a model: `high` to `xhigh` for Opus and Sonnet, `medium` to `high` for Fable.
  Those are two kinds of step: version 2.1.356 gives Fable the same instructions at `medium` as at `high` and
  only the model's own effort differs, while `xhigh` changes the instructions too.
- **A second allowance.** If the stop comes before the order ends, the run may go on under a second subscription, from
  the start of that one's own week: the same order from where it stopped, the same arms, the same stop at 90 %. No
  result is read in between.
- **One image a case.** The image that holds a case's repository is built once, before the run, where each review used to
  build it again. In the smoke, 20 trials of one very large repository passed their time to set up; none of
  them had begun a review. The level now reaches a review through its reviewer, so that one job still holds all the arms of
  a case, interleaved.
- **One more reason for a void review:** Claude Code's own record of the review names another effort than the arm's
  level, or none. In the first smoke it named the arm's level in 36 of 36.
- **The smoke test is run again**, as registered above for any change to the harness. The first one's 36 reviews do not
  count and are not scored.

## Second change of 2026-12-25: the second allowance starts before the stop

Made after 33 of the 60 cases had run (396 reviews, none void) and before any review was scored or any finding was
judged. Only cost, time and whether a review counted had been looked at.

- **The switch.** The section above lets a second subscription take over once the first reaches its stop, from the start
  of its own week. The people who run this study chose to change over earlier: the first allowance read 57 %, and the
  second read 11 % of a week already begun. No result played a part, because none had been read.
- **What stays.** The order goes on from case 34, with the same arms, the same version of Claude Code, the same images
  and 8 reviews at once. The stop is 90 % of the second allowance, still read before every 5 cases. The change falls
  between two batches, so all 12 reviews of any case ran under one subscription.
- **A fault in the reading, found after the smoke test.** During the smoke the allowance was read from an old sample, so
  it seemed not to move. It touched no review. It was repaired before case 4, and a reading more than five minutes old
  now stops the run.
