from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import uncertainty_replay as ur


def frame(n=400, seed=0, spread=1.0, gw=1):
    rng = np.random.default_rng(seed)
    q50 = rng.uniform(1, 4, n)
    return pd.DataFrame({"GW": gw, "player_id": range(n), "fixture": 1, "position": rng.choice(["DEF", "MID"], n),
                         "chance_of_playing_next_round": rng.choice([np.nan, 50, 100], n), "minutes_avg5": rng.choice([30, 90], n),
                         "prediction_q10": q50 - 1, "prediction_q50": q50, "prediction_q90": q50 + 2,
                         "target_points": q50 + rng.normal(0, spread, n) * 2})


class Base:
    def predict(self, data):
        return np.full(len(data), 3.0)

    def probabilities(self, data):
        return np.tile([.1, .2, .7], (len(data), 1))

    def quantiles(self, data):
        return np.tile([1.0, 2.0, 4.0], (len(data), 1))


class IntervalCalibrationTest(unittest.TestCase):
    def test_policy_leaves_expected_points_probabilities_and_median_unchanged(self):
        rows = frame(10)
        policy = ur.IntervalCalibrated(Base(), {("all", "low"): 2.0, ("all", "high"): 0.5})
        np.testing.assert_array_equal(policy.predict(rows), Base().predict(rows))
        np.testing.assert_array_equal(policy.probabilities(rows), Base().probabilities(rows))
        q = policy.quantiles(rows)
        np.testing.assert_allclose(q[:, 1], 2.0)
        np.testing.assert_allclose(q[:, 0], 0.0)   # 2 - 2 × (2 - 1)
        np.testing.assert_allclose(q[:, 2], 3.0)   # 2 + 0.5 × (4 - 2)

    def test_scales_widen_too_narrow_intervals_and_fall_back_for_small_groups(self):
        wide = ur.fit_scales(frame(2000, spread=3.0))
        self.assertGreater(wide[("all", "high")], 1.0)
        small = frame(60)
        small.loc[:4, "position"] = "GK"
        scales = ur.fit_scales(small)
        self.assertIsNone(scales[("GK", "low")])
        q = ur.apply_scales(small.iloc[:5], scales)
        self.assertTrue(np.isfinite(q).all())

    def test_forward_fit_uses_only_earlier_rounds(self):
        rounds = [frame(300, seed=i, gw=i + 1, spread=1.0 if i < 2 else 9.0) for i in range(3)]
        per_round, total = ur.calibrate_forward(rounds)
        self.assertEqual([r["GW"] for r in per_round], [2, 3])  # first round has no history
        same = ur.apply_scales(rounds[1], ur.fit_scales(rounds[0]))
        np.testing.assert_allclose(per_round[0]["after"]["mean_width_starters"],
                                   (same[:, 2] - same[:, 0])[rounds[1].minutes_avg5.ge(60)].mean())
        self.assertIn("goal_met", total)


class BigScorerTest(unittest.TestCase):
    def test_distribution_probability_matches_the_piecewise_linear_quantiles(self):
        rows = pd.DataFrame({"player_id": [1, 2, 2], "prediction_q10": [0, 0, 0], "prediction_q50": [2, 2, 2],
                             "prediction_q90": [10, 6, 6]})
        p = ur.distribution_probability(rows)
        self.assertAlmostEqual(p[1], 0.1)                    # Q90 = 10
        self.assertAlmostEqual(p[2], 0.0, places=6)          # above Q90 the line only reaches 6 + 4 = 10 at p = 1

    def test_captain_rules_ceiling_and_floor(self):
        elements = [{"id": i, "element_type": t, "team": i, "now_cost": 45, "selected_by_percent": 50 if i == 9 else 1, "can_select": True}
                    for i, t in enumerate([1, 1, 2, 2, 2, 2, 2, 3, 3, 3, 3, 3, 4, 4, 4], start=1)]
        positions = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
        table = pd.DataFrame({"player_id": [e["id"] for e in elements], "position": [positions[e["element_type"]] for e in elements],
                              "prediction": np.arange(15, dtype=float), "p_distribution": np.nan,
                              "p_hgb": [0.5 if i == 13 else 0.01 for i in range(1, 16)],
                              "actual": [20.0 if i == 12 else 2.0 for i in range(1, 16)],
                              "owned": [50 if i == 9 else 1 for i in range(1, 16)]})
        points = ur.captain_points(table, elements, count=1).set_index("rule")
        self.assertEqual(points.loc["expected_points", "captain"], 15)
        self.assertEqual(points.loc["p10_hgb", "captain"], 13)
        self.assertEqual((points.loc["ceiling_hindsight", "captain"], points.loc["ceiling_hindsight", "points"]), (12, 20.0))
        self.assertEqual(points.loc["floor_most_owned", "captain"], 9)
        self.assertNotIn("p10_distribution", points.index)  # no quantiles: rule left out

    def test_brier_uses_common_rows(self):
        table = pd.DataFrame({"hit": [1, 0, 0], "a": [1.0, 0.0, np.nan], "b": [0.5, 0.5, 0.5]})
        self.assertEqual(ur.brier(table, ["a", "b"]), {"player_rounds": 2, "a": 0.0, "b": 0.25})


if __name__ == "__main__":
    unittest.main()
