import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import joblib
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import maintenance_refit
import uncertainty_models


def challenger(root: Path, name="refit_20261210"):
    folder = root / "artifacts/challengers" / name
    folder.mkdir(parents=True)
    joblib.dump({"model": "fitted", "model_family": "market_hgb", "production_eligible": False}, folder / "model.joblib")
    (folder / "challenger.json").write_text(json.dumps({"name": name, "model_file": "model.joblib", "production_eligible": False,
                                                        "registered_at": "2026-12-10T20:00:00+00:00", "current_season_gameweeks": [1, 14]}))
    (root / "artifacts/models").mkdir(parents=True)
    return name


def v3(rows):
    return {"counted": rows, "criterion_document_sha256": "x", "bundles": []}


class PromotionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.name = challenger(self.root)
        self.production = mock.patch.object(maintenance_refit, "_production", return_value={"model_path": None})
        self.production.start()

    def tearDown(self):
        self.production.stop()
        self.tmp.cleanup()

    def promote(self, rows, yes):
        with mock.patch("prospective_loop.criterion_v3_section", return_value=v3(rows)), mock.patch("builtins.print"):
            return maintenance_refit.promote(self.root, self.name, yes=yes)

    def test_refuses_without_counted_rounds_or_with_the_rule_not_met(self):
        failing = {"model": self.name, "rounds": 4, "mae_diff_mean": 0.008, "mae_diff_ci": [-0.002, 0.018],
                   "pinball_diff_mean": 0.0, "refit_rule_met": False}
        for rows in ([], [failing], [{**failing, "model": "refit_other", "refit_rule_met": True}]):
            with self.assertRaises(SystemExit):
                self.promote(rows, yes=True)
        self.assertEqual(list((self.root / "artifacts/models").iterdir()), [])

    def test_rule_met_needs_yes_and_then_writes_an_eligible_production_artifact(self):
        passing = [{"model": self.name, "rounds": 5, "mae_diff_mean": -0.001, "mae_diff_ci": [-0.006, 0.004],
                    "pinball_diff_mean": 0.0, "refit_rule_met": True}]
        self.assertIsNone(self.promote(passing, yes=False))
        self.assertEqual(list((self.root / "artifacts/models").iterdir()), [])
        destination = self.promote(passing, yes=True)
        self.assertTrue(destination.name.startswith(f"production_{self.name}_"))
        self.assertTrue(joblib.load(destination / "model.joblib")["production_eligible"])
        settings = json.loads((destination / "settings.json").read_text())
        self.assertEqual((settings["production_eligible"], settings["promoted_from"]), (True, self.name))
        self.assertTrue(settings["non_inferiority"]["passed"])
        # The challenger itself is untouched.
        self.assertFalse(joblib.load(self.root / "artifacts/challengers" / self.name / "model.joblib")["production_eligible"])

    def test_no_script_calls_promote(self):
        callers = [p for p in [*ROOT.glob("src/*.py"), ROOT / "update.sh", ROOT / "run_app.py"]
                   if p.name != "maintenance_refit.py" and p.exists() and "maintenance_refit.py promote" in p.read_text()
                   or (p.suffix == ".py" and p.name != "maintenance_refit.py" and "maintenance_refit.promote" in p.read_text())]
        self.assertEqual(callers, [])


class TrainReportTest(unittest.TestCase):
    def test_train_registers_once_and_writes_the_report_with_replay_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            replay = root / "artifacts/replay/20261210T182308Z"
            replay.mkdir(parents=True)
            row = {"model": "refit_recipe", "rounds": 8, "mae_diff_mean": 0.010, "mae_diff_ci": [0.002, 0.020],
                   "pinball_diff_mean": -0.001, "points_diff_mean": 0.18, "points_ci": [-0.87, 1.15]}
            (replay / "summary.json").write_text(json.dumps({"sources": {"replay": {"against": {"incumbent": [row]}}}}))

            def fake_refit(root_, features, name):
                challenger(root_, name)
            with mock.patch("challengers.train_refit", side_effect=fake_refit) as refit, \
                    mock.patch("prospective_loop.criterion_v3_section", return_value=v3([])):
                folder = maintenance_refit.train(root, root / "features", "refit_20261210")
                maintenance_refit.train(root, root / "features", "refit_20261210")  # same day: report only
            self.assertEqual(refit.call_count, 1)
            result = json.loads((folder / "non_inferiority.json").read_text())
            self.assertEqual((result["passed"], result["reason"]), (False, "no counted v3 rounds yet"))
            self.assertEqual(result["replay_refit_recipe"]["mae_diff_ci"], [0.002, 0.020])
            self.assertEqual(result["rule"]["mae_margin"], 0.010)


class QuantileReportTest(unittest.TestCase):
    def test_fold_metrics_and_checks(self):
        rng = np.random.default_rng(1)
        frame = lambda n: pd.DataFrame({"season": "s", "GW": 1, "fixture": range(n), "player_id": range(n),
                                        "position": rng.choice(["DEF", "MID"], n), "minutes_avg5": rng.choice([30, 90], n),
                                        "target_points": rng.poisson(2, n).astype(float)})
        train, validation = frame(400), frame(200)

        class Fixed:
            def predict_quantiles(self, rows):
                return np.column_stack([np.zeros(len(rows)), np.full(len(rows), 2.0), np.full(len(rows), 4.0)])
        metrics, rows = uncertainty_models.score_fold(train, validation, Fixed())
        inside = validation.target_points.between(0, 4).mean()
        self.assertAlmostEqual(metrics["coverage_q10_q90"], inside)
        self.assertEqual(list(rows.columns[-3:]), ["q10", "q50", "q90"])
        folds = pd.DataFrame([{"season": "2023-24", **metrics}, {"season": "2024-25", **metrics}])
        report = uncertainty_models.judge(folds, metrics)
        self.assertEqual(report["validation_seasons"], ["2023-24", "2024-25"])
        self.assertEqual(report["evaluation_eligible"], all(report["checks"].values()))
        self.assertIn("2025-26", report["test_season"])


if __name__ == "__main__":
    unittest.main()
