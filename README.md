# two-draws

How much does one agentic code review vary from the next? This repository will hold a benchmark of run-to-run variance, effort and model size in agentic code review: the harness, the corpus and the results.

Nothing has been scored yet. The design is registered here, in a public pull request, before the first scored review.

## What is here

- `PREREGISTRATION.md`: the question, the grid, the cases, the stopping rule and the measures.
- `repos.txt`: the projects the cases are drawn from.
- `two_draws/`: the harness, in standard-library Python 3.11 or later. `fetch` clones the projects, `mine` finds candidates, `confirm` checks them
  with two models, `corpus` freezes the order, `adapter` writes one Harbor task and builds one image for each case, `run` starts
  the reviews and stops them, `scan` looks for a leaked credential, `void` says which reviews do not count.
- The scorer, in the same folder: `findings` checks every review for void once more and lists its findings, `place` says where a fix
  changed the code a reviewer saw, `pool` mixes false findings in and hides who found what, `judge` asks the blind judges, `score`
  computes the registered measures. It was fixed before the first finding was judged.
- `docker/`: the image a review runs in.

Score a finished run. `pool` and `judge` ask models and cost money; `score` costs nothing and gives the same numbers every time:

```bash
python -m two_draws.findings RUN_DIR TASKS_DIR corpus.json SCORE_DIR
python -m two_draws.pool SCORE_DIR CLONES_DIR          # a model writes the decoys
python -m two_draws.judge SCORE_DIR CLONES_DIR --budget DOLLARS
python -m two_draws.score SCORE_DIR
```

Run the tests, which need git and no network:

```bash
python -m unittest
```
