import pathlib
import unittest

from two_draws import mine, plan

ROOT = pathlib.Path(__file__).parent.parent


class Registered(unittest.TestCase):
    def test_the_registration_states_the_plan(self):
        text = (ROOT / "PREREGISTRATION.md").read_text()
        for value in (*plan.MODELS, *(f"| `{level}` |" for _, level in plan.ARMS), plan.SEED, plan.WINDOW_START, plan.CLAUDE_CODE, plan.HARBOR,
                      *plan.ALLOWED_HOSTS, f"{plan.BUG_CASES} bug", f"{plan.CLEAN_CASES} clean",
                      f"fewer than {plan.BUG_FLOOR}", f"{plan.STOP_PERCENT:g} %", f"every {plan.BATCH_CASES} cases",
                      f"{plan.reviews_per_case()} reviews", f"{plan.CLEAN_AGE_DAYS} days"):
            self.assertIn(value, text)

    def test_the_frame(self):
        rows = mine.frame(ROOT / "repos.txt")
        self.assertEqual(len({name for _, name in rows}), len(rows))
        self.assertEqual({language for language, _ in rows}, set(mine.SOURCE))
