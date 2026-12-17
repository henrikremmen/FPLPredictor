from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import criterion_v2
import criterion_v3
from criterion_v3 import CRITERION_V3


def rows(differences: dict[str, list[float]], players: int = 50, pinball: dict[str, float] | None = None) -> pd.DataFrame:
    """Cohort rows where each model's absolute error is the incumbent's plus a per-round difference."""
    out, rng = [], np.random.default_rng(0)
    rounds = max(len(v) for v in differences.values())
    for number in range(rounds):
        base = rng.uniform(0, 3, players)
        for model, diffs in {"incumbent": [0.0] * rounds, **differences}.items():
            if number < len(diffs):
                out.append(pd.DataFrame({"round": f"r{number}", "player_id": range(players), "model": model,
                                         "abs_error": base + diffs[number],
                                         "pinball": 1.0 + (pinball or {}).get(model, 0.0)}))
    return pd.concat(out, ignore_index=True)


class CriterionV3Test(unittest.TestCase):
    def test_registration_keeps_v2_method_and_leaves_v2_alone(self):
        for key in ("primary_challenger", "reference", "min_rounds", "confidence", "resamples", "cohort"):
            self.assertEqual(CRITERION_V3[key], criterion_v2.CRITERION_V2[key])
        self.assertEqual((criterion_v2.CRITERION_V2["version"], criterion_v2.CRITERION_V2["seed"]), (2, 20261106))
        self.assertEqual((CRITERION_V3["version"], CRITERION_V3["first_event"]), (3, 16))
        self.assertTrue((ROOT / CRITERION_V3["document"]).exists())
        self.assertGreater(pd.Timestamp(CRITERION_V3["registered"]), pd.Timestamp(criterion_v2.CRITERION_V2["registered"]))
        # v2's own numbers do not move when v3 reuses its code with another seed.
        frame = rows({"features_v2_20261106": [-0.05, -0.02, 0.01, -0.04]})
        self.assertEqual(criterion_v2.summarize(frame), criterion_v2.summarize(frame, criterion_v2.CRITERION_V2))
        values = np.array([-0.05, -0.02, 0.01, -0.04])
        self.assertFalse(np.array_equal(criterion_v2._bootstrap(values)[2], criterion_v2._bootstrap(values, CRITERION_V3)[2]))

    def test_refit_rule_is_non_inferiority_with_four_rounds_margin_and_pinball_guard(self):
        steady = [0.002, -0.003, 0.004, -0.001]
        summary = {r["model"]: r for r in criterion_v3.summarize(rows({
            "refit_ok": steady, "refit_three_rounds": steady[:3], "refit_worse": [0.012, 0.015, 0.011, 0.014],
            "refit_noisy": [0.03, -0.03, 0.03, -0.03], "other": steady}))}
        self.assertTrue(summary["refit_ok"]["refit_rule_met"])
        self.assertLess(summary["refit_ok"]["mae_diff_ci"][1], 0.010)
        self.assertFalse(summary["refit_ok"]["criterion_met"])  # not worse is not the same as better
        self.assertEqual(summary["refit_ok"]["role"], "maintenance refit")
        self.assertFalse(summary["refit_three_rounds"]["refit_rule_met"])
        self.assertFalse(summary["refit_worse"]["refit_rule_met"])
        self.assertFalse(summary["refit_noisy"]["refit_rule_met"])  # mean 0, but the upper bound is above the margin
        self.assertIsNone(summary["other"]["refit_rule_met"])  # the rule is only for refits of the production recipe
        guarded = {r["model"]: r for r in criterion_v3.summarize(rows({"refit_ok": steady}, pinball={"refit_ok": 0.003}))}
        self.assertFalse(guarded["refit_ok"]["refit_rule_met"])

    def test_power_helpers(self):
        self.assertEqual(criterion_v3.refit_rounds_needed(0.010), 8)
        self.assertEqual(criterion_v3.refit_rounds_needed(0.001), 4)  # never below the minimum
        self.assertGreater(criterion_v3.refit_rounds_needed(0.015, true_difference=0.005),
                           criterion_v3.refit_rounds_needed(0.015))
        effect = criterion_v3.detectable_effect(0.032, 8)
        self.assertAlmostEqual(effect, 0.0317, places=3)
        self.assertLessEqual(criterion_v2.rounds_needed(0.032, effect * 1.001), 8)


if __name__ == "__main__":
    unittest.main()
