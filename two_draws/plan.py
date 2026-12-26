"""The registered plan, in one place. PREREGISTRATION.md states these values; tests/test_plan.py holds the two together."""

WINDOW_START = "2026-11-01"      # a scored pull request landed on or after this day (UTC)
SEED = "two-draws/2026-12-22"    # orders the candidates, then the cases
BUG_CASES, CLEAN_CASES = 52, 8
BUG_FLOOR = 30                   # fewer confirmed bug cases than this is a pilot, and is labelled one
PER_REPO = 3                     # no project gives more than this many cases of one kind
CLEAN_AGE_DAYS = 21              # a clean case has had this long for a fix to appear

MODELS = ("claude-opus-5-6", "claude-sonnet-5-6", "claude-fable-5-2")
ARMS = tuple((model, level) for model, levels in zip(MODELS, (("high", "xhigh"), ("high", "xhigh"), ("medium", "high")))
             for level in levels)
RUNS = 2
CLAUDE_CODE = "2.1.356"
HARBOR = "0.31.0"
CONFIRMERS = ("claude-sonnet-5-6", "claude-fable-5-2")

STOP_PERCENT = 90.0              # the subscription week's reading at which the reviews stop
CASE_SHARE = 2.3                 # points of a week one case is taken to use until a batch has measured it
WINDOW_POINTS = 2.6              # points of the five-hour window that go with one point of the week
WINDOW_PERCENT = 90.0            # no batch starts that would take the five-hour window past this reading
BATCH_CASES = 5                  # the week is read before every batch: 5 cases are 60 reviews
PARALLEL = 8

ALLOWED_HOSTS = ("api.anthropic.com",)

# Size limits, on source lines (tests, docs, generated and vendored files left out).
FIX_REMOVED_MAX, FIX_FILES_MAX = 60, 5
PR_ADDED_MIN, PR_ADDED_MAX, PR_FILES_MAX = 10, 2000, 50
PR_COMMITS_MAX = 40              # a branch longer than this would not fit the history a task holds


def reviews_per_case():
    return len(ARMS) * RUNS


def prompt(base, head, level="<level>"):
    """A task holds it with the level open; the reviewer puts its arm's in. Both include flags on every arm: below `max` the command hides nits and older bugs on some models only."""
    return (f"/code-review {level} --include-nits --include-pre-existing --max-findings all {base}...{head}\n")


# The scoring. The registration states the first three; the rest were fixed before the first finding was judged.
NEAR_LINES = 10                  # a finding this close to a line the fix changed is matched by place
JUDGE, SECOND_JUDGE = "claude-opus-5-6", "claude-fable-5-2"
SECOND_SHARE = 5                 # the second judge reads one batch in this many
DECOY_WRITER = "claude-sonnet-5-6"   # neither judge writes or checks a decoy
JUDGE_LEVEL = "high"
DECOYS = 4                       # at most, for each case; two of a bug case's lie where its fix is, if two there pass
BATCH_FINDINGS = 20
RESAMPLES = 10_000
AT_ONE_LEVEL = (("claude-opus-5-6", "claude-sonnet-5-6"), ("claude-fable-5-2", "claude-opus-5-6"),
                ("claude-fable-5-2", "claude-sonnet-5-6"))      # compared at `high`, the first minus the second
LIKE_COST = 1.5                  # two runs of an arm stand beside one run of another that costs within this factor
