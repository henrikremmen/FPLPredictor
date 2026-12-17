from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import decision_backtest
import prospective_loop
import replay
from test_prospective_loop import fake_capture


def gz(path: Path, payload):
    path.write_bytes(gzip.compress(json.dumps(payload).encode()))


class DecisionMeasureTest(unittest.TestCase):
    def test_best_xi_is_legal_and_takes_the_highest_scores(self):
        positions = np.array([0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3])
        scores = np.array([5, 9, 1, 1, 1, 8, 8, 9, 9, 9, 9, 9, 7, 7, 7], float)
        xi = decision_backtest.best_xi(positions, scores)
        self.assertEqual(xi.sum(), 11)
        self.assertEqual(np.bincount(positions[xi], minlength=4).tolist(), [1, 3, 5, 2])  # 3 DEF minimum beats a third FWD
        self.assertTrue(xi[1] and not xi[0])

    def test_best_single_transfer_respects_budget_and_club_limit(self):
        market = pd.DataFrame({"player_id": range(1, 21), "position": ["GK"] * 2 + ["DEF"] * 6 + ["MID"] * 7 + ["FWD"] * 5,
                               "team": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 1],
                               "value": [40] * 20, "actual_points": [2.0] * 20})
        squad = [1, 2, 3, 4, 5, 6, 7, 9, 10, 11, 12, 13, 16, 17, 18]
        forecast = pd.Series(1.0, index=market.player_id)
        forecast[[8, 14, 15]] = 5.0          # a DEF and two MIDs worth buying
        market.loc[market.player_id.eq(8), "value"] = 41 + 1000 - 40 * 15  # one more than the bank allows
        market.loc[market.player_id.eq(14), "actual_points"] = 12.0
        result = decision_backtest.synthetic_decisions(market, {"m": forecast}, [squad])
        self.assertTrue(result.transfer.iloc[0])
        # 14 comes in (8 is too expensive); 14 also captains: 10 starters at 2 + 12 + 12.
        self.assertEqual(result.points.iloc[0], 2.0 * 10 + 12.0 * 2)
        none = decision_backtest.synthetic_decisions(market, {"m": pd.Series(1.0, index=market.player_id)}, [squad])
        self.assertFalse(none.transfer.iloc[0])

    def test_summary_is_paired_by_squad_and_reports_detectable_effect(self):
        table = pd.DataFrame([{"round": r, "squad": s, "model": m, "points": 50 + s + (r + 1) * (m == "b")}
                              for r in range(4) for s in range(3) for m in ("a", "b")])
        row = decision_backtest.synthetic_summary(table, "a", ["round"])[0]
        self.assertEqual((row["model"], row["rounds"], row["mean_points_diff"]), ("b", 4, 2.5))
        self.assertGreater(row["detectable_effect"], 0)
        self.assertLessEqual(row["ci"][0], 2.5)


    def test_retrain_reports_the_measure_next_to_the_gate_without_replacing_it(self):
        lines = (ROOT / "update.sh").read_text().splitlines()
        gate = lines.index("  $py src/decision_backtest.py")
        self.assertTrue(lines[gate + 2].startswith('  $py src/decision_backtest.py --synthetic "artifacts/decision_synthetic_'))
        self.assertEqual(lines[gate + 3], "  $py src/production_models.py")
        self.assertEqual(lines[gate - 1], "  $py src/uncertainty_models.py  # M26: Q10–Q90 judged again on the new evaluation artifact")
        self.assertEqual(lines[gate + 5], "  $py src/maintenance_refit.py train --features data/processed")


class ReplayInputTest(unittest.TestCase):
    def test_observation_is_a_capture_after_the_previous_deadline_else_a_snapshot_else_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deadline = datetime.now(timezone.utc) + timedelta(hours=2)
            fake_capture(root, deadline)  # GW8 forecast made 30 minutes ago
            events = [{"id": 6, "deadline_time": (deadline - timedelta(days=14)).isoformat(), "finished": True, "data_checked": True},
                      {"id": 7, "deadline_time": (deadline - timedelta(days=7)).isoformat(), "finished": True, "data_checked": True},
                      {"id": 8, "deadline_time": deadline.isoformat(), "finished": True, "data_checked": True}]
            snap = root / "fpl-data/snapshots/2026-27/x"
            snap.mkdir(parents=True)
            gz(snap / "bootstrap.json.gz", {})
            received = (deadline - timedelta(days=9)).isoformat()  # between GW6 and GW7
            (snap / "manifest.json").write_text(json.dumps({"status": "complete", "capture_phases": ["daily", "24h"],
                                                            "files": {"bootstrap": {"received_at": received}}}))
            plan = {e["GW"]: e for e in replay.observations(root, events)}
            self.assertEqual((plan[8]["kind"], plan[7]["kind"]), ("capture", "snapshot"))
            self.assertEqual(plan[7]["checkpoints"], ["24h"])
            self.assertNotIn(6, plan)  # no earlier deadline to start from
            self.assertAlmostEqual(plan[8]["hours_before_deadline"], 2.5, places=1)

    def test_capture_rows_keep_pre_deadline_prices_and_drop_capture_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = fake_capture(Path(tmp), datetime.now(timezone.utc) + timedelta(hours=2))
            rows = pd.read_csv(snapshot / "horizon_fixture_forecast.csv").assign(now_cost=55)
            rows.to_csv(snapshot / "horizon_fixture_forecast.csv", index=False)
            replayed, elements = replay.capture_rows(snapshot, 8)
            self.assertNotIn("prediction", replayed)
            self.assertNotIn("p_zero_minutes", replayed)
            self.assertEqual(set(replayed.now_cost), {55})
            self.assertEqual(len(elements), 160)

    def test_snapshot_rows_take_price_and_status_from_the_snapshot_and_only_finished_matches(self):
        """T8: a later capture supplies history values, never prices, status or unfinished matches."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deadline = datetime(2026, 12, 1, 18, 30, tzinfo=timezone.utc)
            snap, later = root / "snap", root / "later"
            snap.mkdir(); later.mkdir()
            elements = [{"id": i, "element_type": 1 + i % 4, "team": 1 + i % 2, "web_name": f"P{i}", "now_cost": 50,
                         "status": "a", "chance_of_playing_next_round": None, "ep_next": "1.0", "total_points": 10,
                         "first_name": "A", "second_name": str(i)} for i in range(1, 9)]
            elements[0].update(now_cost=61, status="d", chance_of_playing_next_round=50)
            fixtures = [{"id": 1, "event": 12, "team_h": 1, "team_a": 2, "kickoff_time": "2026-11-28T15:00:00Z", "finished": True,
                         "team_h_score": 2, "team_a_score": 0, "team_h_difficulty": 3, "team_a_difficulty": 3},
                        {"id": 2, "event": 12, "team_h": 2, "team_a": 1, "kickoff_time": "2026-11-30T15:00:00Z", "finished": False,
                         "team_h_score": None, "team_a_score": None, "team_h_difficulty": 3, "team_a_difficulty": 3},
                        {"id": 3, "event": 13, "team_h": 1, "team_a": 2, "kickoff_time": "2026-12-02T19:00:00Z", "finished": False,
                         "team_h_score": None, "team_a_score": None, "team_h_difficulty": 3, "team_a_difficulty": 3}]
            bootstrap = {"elements": elements, "teams": [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}],
                         "events": [{"id": 13, "deadline_time": deadline.isoformat()}]}
            gz(snap / "bootstrap.json.gz", bootstrap)
            gz(snap / "fixtures.json.gz", fixtures)
            at = "2026-11-29T03:36:00+00:00"
            (snap / "manifest.json").write_text(json.dumps({"season": "2026-27", "files": {
                "bootstrap": {"received_at": at}, "fixtures": {"received_at": at}}}))
            stats = {"minutes": 90, "total_points": 6, "goals_scored": 0, "assists": 0, "bonus": 0, "bps": 10, "starts": 1}
            for element in elements:
                gz(later / f"player_{element['id']}.json.gz", {"history": [
                    {"fixture": 1, "round": 12, "kickoff_time": "2026-11-28T15:00:00Z", **stats},
                    {"fixture": 2, "round": 12, "kickoff_time": "2026-11-30T15:00:00Z", **stats, "total_points": 15}]})
            rows, _ = replay.snapshot_rows(snap, 13, deadline.isoformat(), later)
            first = rows[rows.player_id.eq(1)].iloc[0]
            self.assertEqual((first.now_cost, first.status_doubtful, first.chance_of_playing_next_round), (61, 1, 50))
            self.assertEqual(set(rows.fixture), {3})
            self.assertEqual(first.points_avg5, 6.0)  # fixture 2 was not finished at the snapshot


class LadderTest(unittest.TestCase):
    def test_leaderboard_and_model_card_show_the_newest_replay_against_ep_next(self):
        from data_quality import model_card
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for stamp, value in (("20261201T000000Z", 9.0), ("20261210T000000Z", 1.5)):
                folder = root / "artifacts/replay" / stamp
                folder.mkdir(parents=True)
                row = {"model": "incumbent", "rounds": 8, "points_diff_mean": value, "points_ci": [-1.0, 4.0],
                       "mae_diff_mean": -0.2, "mae_diff_ci": [-0.3, -0.1], "extra": "dropped"}
                (folder / "summary.json").write_text(json.dumps({"generated_at": stamp, "explored_season_caveat": "2025-26 used before",
                    "sources": {"replay": {"rounds": ["replay_gw5"], "against": {"fpl_ep_next": [row], "incumbent": []}}}}))
            ladder = prospective_loop.skill_ladder(root)
            self.assertEqual(ladder["replay_folder"], "artifacts/replay/20261210T000000Z")
            self.assertEqual(ladder["sources"]["replay"]["rows"][0]["points_diff_mean"], 1.5)
            self.assertNotIn("extra", ladder["sources"]["replay"]["rows"][0])
            prospective_loop.leaderboard(root)
            text = (root / "artifacts/prospective_eval/leaderboard.md").read_text()
            self.assertIn("## Skill ladder (E8; diagnostics, never counted)", text)
            self.assertIn("2025-26 was used before", text.splitlines()[2])  # T9 at the top of the leaderboard
            self.assertIn("| incumbent | 8 | +1.50 | -1.00 … +4.00 | -0.200 | -0.300 … -0.100 |", text)
            self.assertEqual(model_card(root)["skill_ladder"]["reference"], "fpl_ep_next")

    def test_compare_pairs_players_within_rounds(self):
        metrics = pd.DataFrame([{"round": r, "player_id": p, "model": m, "abs_error": 1.0 + (0.1 * (r + 1) if m == "b" else 0),
                                 "pinball": 1.0} for r in range(3) for p in range(5) for m in ("a", "b")])
        decisions = pd.DataFrame([{"round": r, "squad": s, "model": m, "points": 50.0 + (m == "b")}
                                  for r in range(3) for s in range(2) for m in ("a", "b")])
        row = replay.compare(metrics, decisions, "a")[0]
        self.assertEqual((row["model"], row["rounds"]), ("b", 3))
        self.assertAlmostEqual(row["mae_diff_mean"], 0.2)
        self.assertEqual((row["points_diff_mean"], row["pinball_diff_mean"]), (1.0, 0.0))


if __name__ == "__main__":
    unittest.main()
