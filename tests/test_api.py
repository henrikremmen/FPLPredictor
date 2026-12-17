import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import json
from dataclasses import replace
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("FPL_SESSIONS_DB_PATH", ":memory:")

os.environ["FPL_API_TOKEN"] = ""  # the tests run without the API token, whatever .env says
os.environ["FPL_SESSIONS_DB_PATH"] = ":memory:"  # and never write test sessions into data/local/sessions.db
import api
from fpl_app import AppError, ImportedTeam
from session_store import SessionRegistry


def player(player_id, position, points):
    return {
        "id": player_id, "name": f"P{player_id}", "position": position,
        "team_id": player_id, "team": f"T{player_id}", "price": 50,
        "selling_price": 50, "purchase_price": 50,
        "recommended_points": float(points), "decision_points": float(points),
        "planned_fixtures": 1, "opponent": "OPP (H)", "status": "a",
    }


def fake_team() -> ImportedTeam:
    positions = ["GK"] * 2 + ["DEF"] * 5 + ["MID"] * 5 + ["FWD"] * 3
    squad = pd.DataFrame([
        player(index, position, 20 - index)
        for index, position in enumerate(positions, 1)
    ])
    weekly = squad.copy()
    weekly["forecast_event"] = 5
    status = {
        chip: {"available": True, "used_event": None, "half": 1,
               "expires_after_gw": 19, "blocked_consecutive": False}
        for chip in ["wildcard", "free_hit", "triple_captain", "bench_boost"]
    }
    return ImportedTeam(
        1, 4, 5, "Manager", "Team", 5, 2, squad, squad,
        "2026-09-19T10:00:00Z", Path("forecast.csv"), horizon=1,
        lineup_squad=squad, weekly_market=weekly, chip_status=status,
    )


def team_with_spare_mid() -> ImportedTeam:
    """fake_team() plus an unowned midfielder (99) to swap in for player 12."""
    team = fake_team()
    incoming = pd.DataFrame([player(99, "MID", 12)])
    team.market = pd.concat([team.market, incoming], ignore_index=True)
    team.weekly_market = pd.concat([team.weekly_market, incoming.assign(forecast_event=5)], ignore_index=True)
    return team


def settle(job):
    """Waits for a BackgroundJob's thread to finish."""
    for _ in range(250):
        if job.snapshot()["state"] != "running":
            return
        time.sleep(.02)


SWAP = {"mode": "synchronize", "changes": [{"out_id": 12, "in_id": 99}], "bank": 7, "free_transfers": 0}


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)
        api.RESULTS = api.ResultCache()  # T3 cache: every test starts cold
        warm = patch.object(api, "_warm")  # no background solves while endpoints are mocked
        warm.start()
        self.addCleanup(warm.stop)

    def test_health_and_explicit_local_cors(self):
        payload = self.client.get("/api/health").json()
        self.assertEqual(payload["status"], "ok")
        self.assertIn("uptime_seconds", payload)
        self.assertIn("active_sessions", payload)
        response = self.client.options("/api/health", headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["access-control-allow-origin"],
                         "http://localhost:5173")

    def test_import_update_and_get_team(self):
        with tempfile.TemporaryDirectory() as temporary, patch(
            "api.ROOT", Path(temporary)
        ), patch("api.import_team", return_value=fake_team()):
            response = self.client.post("/api/team/import", json={
                "reference": "1", "horizon": 1, "risk_profile": "balanced",
            })
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["lineup"]["formation"], "5-4-1")
            session = body["session_id"]
            updated = self.client.patch(f"/api/team/{session}/settings", json={
                "bank": 17, "free_transfers": 5,
            }).json()
            self.assertEqual(self.client.get(f"/api/team/{session}").status_code, 200)
        self.assertEqual(updated["bank"], 17)
        self.assertEqual(updated["free_transfers"], 5)

    def test_session_survives_in_memory_eviction(self):
        """A session dropped from the in-memory cache (e.g. an API restart)
        must be rebuildable from the durable registry alone."""
        with tempfile.TemporaryDirectory() as temporary, patch(
            "api.ROOT", Path(temporary)
        ), patch("api.import_team", return_value=fake_team()) as mock_import:
            response = self.client.post("/api/team/import", json={
                "reference": "1", "horizon": 1, "risk_profile": "balanced",
            })
            session = response.json()["session_id"]
            mock_import.reset_mock()

            with api.STORE._lock:
                del api.STORE._teams[session]

            response = self.client.get(f"/api/team/{session}")
            self.assertEqual(response.status_code, 200)
            mock_import.assert_called_once_with(
                "1", Path(temporary), horizon=1, risk_profile="balanced",
            )
            self.assertIn(session, api.STORE._teams)

    def test_background_job_rejects_overlap_and_rapid_repeats(self):
        release = threading.Event()
        job = api.BackgroundJob(lambda: release.wait(5), "forecast update", min_interval=60)
        job.start()
        with self.assertRaises(api.HTTPException) as busy:
            job.start()
        release.set()
        settle(job)
        with self.assertRaises(api.HTTPException) as early:
            job.start()
        self.assertEqual((busy.exception.status_code, early.exception.status_code), (409, 429))

    def test_team_refresh_runs_in_background_then_reloads_the_team(self):
        session = api.STORE.add(fake_team())
        fresh = fake_team()
        job = api.BackgroundJob(lambda: None, "forecast update", min_interval=0)
        with patch("api.REFRESH_JOB", job), patch("api.refresh_forecast") as refresh, \
                patch("api.import_team", return_value=fresh), patch("api.load_team_override"):
            response = self.client.post(f"/api/team/{session}/refresh")
            settle(job)
            status = self.client.get("/api/forecast/status").json()
        self.assertEqual((response.status_code, response.json()), (202, {"status": "started"}))
        self.assertEqual(status["state"], "complete")
        refresh.assert_called_once()
        self.assertIs(api.STORE.get(session), fresh)

    def test_top_manager_endpoints(self):
        session = api.STORE.add(fake_team())
        client = TestClient(api.app)
        with tempfile.TemporaryDirectory() as temporary, patch("api.ROOT", Path(temporary)):
            response = client.get(f"/api/team/{session}/top-managers?cohort=legacy")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"available": False, "cohort": "legacy"})
        self.assertEqual(client.get(f"/api/team/{session}/top-managers?cohort=top10").status_code, 422)
        with tempfile.TemporaryDirectory() as temporary, patch("api.ROOT", Path(temporary)):
            self.assertEqual(client.get(f"/api/team/{session}/copy-check").json(), {"available": False})
        job = api.BackgroundJob(lambda: None, "top-manager update", min_interval=0)
        with patch("api.TOP_JOB", job), patch("api.top_managers.collect") as top, \
                patch("api.copy_check.collect") as copies:
            response = client.post(f"/api/team/{session}/top-managers/refresh")
            self.assertEqual((response.status_code, response.json()), (202, {"status": "started"}))
            settle(job)
            self.assertEqual(client.get("/api/top-managers/status").json()["state"], "complete")
        top.assert_called_once()
        copies.assert_called_once_with(api.ROOT, api.STORE.get(session).entry_id)

    def test_manual_squad_endpoint_updates_every_team_view(self):
        team = fake_team()
        incoming = pd.DataFrame([player(99, "MID", 12)])
        team.market = pd.concat([team.market, incoming], ignore_index=True)
        incoming_weekly = incoming.copy()
        incoming_weekly["forecast_event"] = 5
        team.weekly_market = pd.concat(
            [team.weekly_market, incoming_weekly], ignore_index=True
        )
        session = api.STORE.add(team)
        with tempfile.TemporaryDirectory() as temporary, patch(
            "api.ROOT", Path(temporary)
        ):
            options = self.client.get(f"/api/team/{session}/squad-options")
            self.assertEqual(options.status_code, 200)
            response = self.client.patch(f"/api/team/{session}/squad", json={
                "mode": "synchronize",
                "changes": [{"out_id": 12, "in_id": 99}],
                "bank": 7,
                "free_transfers": 0,
            })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["squad_source"], "manual_override")
        self.assertEqual(body["bank"], 7)
        self.assertEqual(body["free_transfers"], 0)
        self.assertIn(99, {row["id"] for row in body["squad"]})
        lineup_ids = {row["id"] for row in body["lineup"]["starters"] + body["lineup"]["bench"]}
        self.assertIn(99, lineup_ids)
        self.assertNotIn(12, lineup_ids)

    def test_a_correction_from_another_session_is_not_overwritten(self):
        team = team_with_spare_mid()
        with tempfile.TemporaryDirectory() as temporary, patch("api.ROOT", Path(temporary)):
            phone, web = api.STORE.add(team), api.STORE.add(team)
            self.assertEqual(self.client.patch(f"/api/team/{phone}/squad", json=SWAP).status_code, 200)
            body = self.client.patch(f"/api/team/{web}/settings", json={"bank": 9, "free_transfers": 1}).json()
            again = self.client.get(f"/api/team/{phone}").json()
        for payload in (body, again):
            self.assertIn(99, {row["id"] for row in payload["squad"]})
            self.assertEqual(payload["bank"], 9)
        self.assertNotIn(99, set(team.squad["id"]))  # the stored team itself was never changed

    def test_reset_keeps_the_correction_when_fpl_is_down(self):
        team = team_with_spare_mid()
        with tempfile.TemporaryDirectory() as temporary, patch("api.ROOT", Path(temporary)):
            session = api.STORE.add(team)
            self.client.patch(f"/api/team/{session}/squad", json=SWAP)
            with patch("api.import_team", side_effect=AppError("FPL is down")):
                response = self.client.post(f"/api/team/{session}/squad/reset")
            self.assertEqual(response.status_code, 400)
            self.assertIsNotNone(api.override_mtime(Path(temporary), team.entry_id))

    def test_only_the_newest_teams_stay_in_memory(self):
        registry = SessionRegistry(Path("."), db_path=":memory:")
        self.addCleanup(registry.close)
        store = api.TeamStore(registry, max_teams=2)
        first = store.add(fake_team())
        store.add(fake_team())
        store.add(fake_team())
        self.assertEqual(len(store), 2)
        with patch("api.import_team", return_value=fake_team()) as rebuild:
            store.get(first)  # evicted, so rebuilt from the registry
        rebuild.assert_called_once()

    def test_analytics_endpoint_passes_event_and_league(self):
        session = api.STORE.add(fake_team())
        expected = {"selected_event": 3, "selected_league_id": 99}
        with patch.object(api.ANALYTICS, "build", return_value=expected) as build:
            response = self.client.get(
                f"/api/team/{session}/analytics?event=3&league_id=99"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        build.assert_called_once_with(api.STORE.get(session), event=3, league_id=99)

    def test_transfer_endpoint_accepts_one_to_five_only(self):
        session = api.STORE.add(fake_team())
        plan = pd.DataFrame([{
            "out": "A + B + C + D + E", "in": "F + G + H + I + J",
            "cost": 25.0, "money_left": 0.5, "lineup_gain": 8.0,
            "expected_gain": 8.0, "hit": 12, "net_gain": -4.0,
            "expected_net_gain": -4.0, "projected_total": 60.0,
            "is_global_optimum": True,
        }])
        with patch("api.recommend_transfers", return_value=plan) as recommend:
            response = self.client.post(
                f"/api/team/{session}/transfers", json={"number": 5}
            )
        self.assertEqual(response.status_code, 200)
        recommend.assert_called_once()
        self.assertTrue(response.json()["global_optimum"])
        self.assertEqual(
            self.client.post(f"/api/team/{session}/transfers", json={"number": 6}).status_code,
            422,
        )

    def test_transfer_endpoint_passes_selected_sales(self):
        session = api.STORE.add(fake_team())
        plan = pd.DataFrame([{
            "out": "P12", "in": "P99", "cost": 5.0, "money_left": 0.5,
            "lineup_gain": 2.0, "expected_gain": 2.0, "hit": 0,
            "net_gain": 2.0, "expected_net_gain": 2.0,
            "projected_total": 60.0, "is_global_optimum": True,
        }])
        with patch("api.recommend_transfers", return_value=plan) as recommend:
            response = self.client.post(
                f"/api/team/{session}/transfers",
                json={"number": 1, "outgoing_ids": [12]},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["outgoing_ids"], [12])
        recommend.assert_called_once_with(
            api.STORE.get(session), number=1, forced_outgoing=[12]
        )

    def test_multiweek_plan_endpoint(self):
        session = api.STORE.add(fake_team())
        payload = {
            "weeks": [{"event": 5, "captain": "P1"}],
            "total_projected_points": 50.0,
            "discounted_objective_points": 50.0,
            "discount": .9,
            "global_optimum": True,
            "caveat": "Static prices",
        }
        with patch("api.plan_with_context", return_value=payload) as planner:
            response = self.client.post(
                f"/api/team/{session}/plan", json={"weeks": 1, "discount": .9}
            )
            chips = self.client.post(f"/api/team/{session}/plan", json={
                "weeks": 1, "chips": True, "bench_weights": [0, .1, .05, 0],
                "requirements": [{"kind": "own_by", "player_id": 3, "event": 5}]})
            missing = self.client.post(f"/api/team/{session}/plan", json={"requirements": [{"kind": "max_club", "limit": 2}]})
            bad = self.client.post(f"/api/team/{session}/plan", json={"bench_weights": [0, 2, 0, 0]})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["global_optimum"])
        self.assertEqual(planner.call_count, 2)
        self.assertEqual(chips.status_code, 200)
        last = planner.call_args
        self.assertEqual((last.kwargs["chips"], last.kwargs["requirements"]),
                         (True, ({"kind": "own_by", "player_id": 3, "event": 5},)))
        self.assertEqual(last.args[0].bench_weights, (0, .1, .05, 0))
        self.assertEqual((missing.status_code, bad.status_code), (422, 422))
        self.assertEqual(
            self.client.post(f"/api/team/{session}/plan", json={"weeks": 9}).status_code,
            422,
        )

    def test_chip_endpoint_returns_strategy(self):
        session = api.STORE.add(fake_team())
        payload = {
            "recommendation": "Save chips for now", "best_by_chip": [],
            "forecast_events": [np.int64(5)],
        }
        with patch("api.recommend_chip_strategy", return_value=payload):
            response = self.client.post(f"/api/team/{session}/chips")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["recommendation"], "Save chips for now")
        self.assertEqual(response.json()["forecast_events"], [5])

    def test_recommended_squads_endpoint(self):
        session = api.STORE.add(fake_team())
        payload = {"forecast_events": [np.int64(5)], "free_hit_by_event": [],
                   "wildcard": {"squad": []}}
        with patch("api.recommend_squads", return_value=payload):
            response = self.client.post(f"/api/team/{session}/recommended-squads")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["forecast_events"], [5])

    def test_strategy_endpoint(self):
        session = api.STORE.add(fake_team())
        payload = {
            "headline": "Roll the free transfer",
            "target_event": np.int64(5),
            "actions": [],
        }
        with patch("api.build_strategy_advice", return_value=payload):
            response = self.client.post(f"/api/team/{session}/strategy")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["headline"], "Roll the free transfer")
        self.assertEqual(response.json()["target_event"], 5)

    def test_shadow_summary_compares_scored_rounds_with_your_net_points(self):
        session = api.STORE.add(fake_team())
        with tempfile.TemporaryDirectory() as tmp, patch("api.ROOT", Path(tmp)):
            self.assertEqual(self.client.get(f"/api/team/{session}/shadow-summary").json(), {"available": False})
            base = Path(tmp) / "artifacts/shadow_season/2026-27_1"
            base.mkdir(parents=True)
            (base / "state_gw10.json").write_text(json.dumps({"first_event": 10, "next_event": 10, "policies": {"incumbent": {"points": 0}}}))
            self.assertEqual(self.client.get(f"/api/team/{session}/shadow-summary").json()["rounds"], 0)
            (base / "state_gw12.json").write_text(json.dumps({"first_event": 10, "next_event": 12,
                "policies": {"incumbent": {"points": 101.0}, "hold": {"points": 90.0}}}))
            history = {"entry/1/history/": {"current": [{"event": 9, "points": 70, "event_transfers_cost": 0},
                {"event": 10, "points": 50, "event_transfers_cost": 4}, {"event": 11, "points": 48, "event_transfers_cost": 0},
                {"event": 12, "points": 99, "event_transfers_cost": 0}]}}
            with patch.object(api.ANALYTICS, "many", return_value=history):
                summary = self.client.get(f"/api/team/{session}/shadow-summary").json()
        self.assertEqual((summary["rounds"], summary["you"], summary["policies"]), (2, 94, {"incumbent": 101.0, "hold": 90.0}))

    def test_autopilot_policy_reaches_the_strategy_and_its_cache_key(self):
        from result_cache import cache_key
        session = api.STORE.add(fake_team())
        seen = []
        with patch("api.build_strategy_advice", side_effect=lambda team: seen.append((team.roll_margin, team.max_hit)) or {"headline": "x"}):
            self.client.post(f"/api/team/{session}/strategy")
            self.client.post(f"/api/team/{session}/strategy", json={"roll_margin": 1.0, "max_hit": 0})
            self.assertEqual(self.client.post(f"/api/team/{session}/strategy", json={"max_hit": 30}).status_code, 422)
        self.assertEqual(seen, [(2.0, None), (1.0, 0)])
        team = fake_team()
        self.assertNotEqual(cache_key(team, "strategy"), cache_key(replace(team, max_hit=4), "strategy"))

    def test_this_week_shows_the_xi_after_the_transfer_and_reuses_the_cache(self):
        team = team_with_spare_mid()
        for frame in (team.market, team.weekly_market):
            frame.loc[frame.id.eq(99), ["recommended_points", "decision_points"]] = 30.0
        session = api.STORE.add(team)
        after = [i for i in range(1, 16) if i != 12] + [99]
        advice = {"headline": "Player 12 → Player 99", "plan": {"weeks": [
            {"transfers_in_ids": [99], "transfers_out_ids": [12], "squad_ids": after}]}}
        robust = {"robustness": {"scenarios": 50, "chosen_share": {"Plan A": .8}}}
        with patch("api.build_strategy_advice", return_value=advice) as strategy, \
                patch("api.recommend_chip_strategy", return_value={"recommendation": "Hold"}), \
                patch("api._scenarios_work", return_value=lambda: robust):
            first = self.client.post(f"/api/team/{session}/this-week").json()
            second = self.client.post(f"/api/team/{session}/this-week").json()
        starters = {row["id"]: row["role"] for row in first["lineup"]["starters"]}
        self.assertEqual(starters.get(99), "C")
        self.assertNotIn(12, starters)
        self.assertEqual(first["robustness"]["chosen_share"], {"Plan A": .8})
        self.assertEqual(first["chips"]["recommendation"], "Hold")
        self.assertEqual((first["sell"], first["buy"]), ([{"id": 12, "name": "P12", "price": 50}],
                                                         [{"id": 99, "name": "P99", "price": 50}]))
        self.assertIn("expected_with_autosubs", first["lineup_value"])
        self.assertTrue(second["strategy"]["cache"]["hit"])
        strategy.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class NewsAssumptionTests(unittest.TestCase):
    """M20: pasted news -> proposals validated at the boundary; nothing applied or stored."""

    def call(self, reply, stop="end_turn"):
        from types import SimpleNamespace
        session = api.STORE.add(fake_team())
        client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: SimpleNamespace(
            stop_reason=stop, content=[SimpleNamespace(type="text", text=json.dumps({"players": reply}))], kwargs=kwargs)))
        with patch("api.chat.client", return_value=client):
            return TestClient(api.app).post(f"/api/team/{session}/news-assumptions", json={"text": "P3 is out, P4 a doubt."})

    def test_unknown_players_are_dropped_and_chances_clamped(self):
        response = self.call([{"player_id": 3, "chance": 1.4, "status": "available", "return_gw": None, "quote": "fit"},
                              {"player_id": 999, "chance": .5, "status": "doubt", "return_gw": None, "quote": "?"},
                              {"player_id": 4, "chance": -.2, "status": "out", "return_gw": 7, "quote": "out"}])
        self.assertEqual(response.status_code, 200)
        proposals = {p["player_id"]: p for p in response.json()["proposals"]}
        self.assertEqual(sorted(proposals), [3, 4])
        self.assertEqual((proposals[3]["chance"], proposals[4]["chance"], proposals[4]["name"]), (1.0, 0.0, "P4"))

    def test_refusal_or_missing_key_is_an_error(self):
        self.assertEqual(self.call([], stop="refusal").status_code, 502)
        session = api.STORE.add(fake_team())
        with patch("api.chat.client", return_value=None):
            missing = TestClient(api.app).post(f"/api/team/{session}/news-assumptions", json={"text": "x"})
        self.assertEqual(missing.status_code, 503)
        too_long = TestClient(api.app).post(f"/api/team/{session}/news-assumptions", json={"text": "x" * 5001})
        self.assertEqual(too_long.status_code, 422)


class LoopEndpointTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api.app)

    def test_lock_runs_in_background_and_rejects_locked_or_closed_window(self):
        import threading
        release = threading.Event()
        job = api.BackgroundJob(lambda: release.wait(5) and {"locked": "loop_gw10_x"}, "loop run", min_interval=0)
        base = {"event": 10, "window_open": True, "locked": False}
        with patch.object(api, "LOOP_JOB", job), patch.object(api.prospective_loop, "status", return_value=base), \
                patch.object(api, "fpl_data_freshness", return_value={}):
            started = self.client.post("/api/loop/lock")
            self.assertEqual(started.json()["job"]["state"], "running")
            self.assertEqual(self.client.post("/api/loop/lock").status_code, 409)  # no overlap
            release.set()
            for _ in range(100):
                if job.snapshot()["state"] != "running":
                    break
                threading.Event().wait(.02)
            self.assertEqual(self.client.get("/api/loop/status").json()["job"]["result"], {"locked": "loop_gw10_x"})
        for state, detail in (({**base, "locked": True}, "already locked"), ({**base, "window_open": False}, "not open")):
            with patch.object(api.prospective_loop, "status", return_value=state), \
                    patch.object(api, "fpl_data_freshness", return_value={}):
                response = self.client.post("/api/loop/lock")
                self.assertEqual(response.status_code, 409)
                self.assertIn(detail, response.json()["detail"])

    def test_failed_loop_is_reported(self):
        def boom():
            raise ValueError("No capture with frozen GW10 forecasts before the deadline")
        job = api.BackgroundJob(boom, "loop run", min_interval=0)
        job.start()
        for _ in range(100):
            if job.snapshot()["state"] != "running":
                break
            __import__("time").sleep(.02)
        self.assertEqual(job.snapshot()["state"], "failed")
        self.assertIn("No capture", job.snapshot()["error"])


class AutoLockTests(unittest.TestCase):
    """Every refresh before a deadline saves the round, and never fails the refresh."""

    def run_lock(self, status, job_state="idle"):
        job = api.BackgroundJob(lambda: {"locked": "loop_gw11_x"}, "loop run", min_interval=0)
        job.state = job_state
        with patch.object(api, "LOOP_JOB", job), patch.object(api.prospective_loop, "status", return_value=status), \
                patch.object(api, "fpl_data_freshness", return_value={}), patch.object(api, "_loop_events", return_value=[]):
            api._lock_if_due()
            if job_state != "running":
                settle(job)
        return job.snapshot()

    def test_every_refresh_saves_while_there_is_a_deadline_ahead(self):
        base = {"event": 11, "window_open": True, "locked": False}
        self.assertEqual(self.run_lock(base)["result"], {"locked": "loop_gw11_x"})
        for state in ({"locked": True}, {"window_open": False}):  # already locked, or days before the deadline
            self.assertEqual(self.run_lock({**base, **state})["result"], {"locked": "loop_gw11_x"})
        self.assertIsNone(self.run_lock({**base, "event": None})["started_at"])
        self.assertIsNone(self.run_lock(base, job_state="running")["started_at"])  # busy: no second start

    def test_a_failing_status_never_fails_the_refresh(self):
        with patch.object(api, "_loop_status", side_effect=OSError("no capture")):
            api._lock_if_due()

    def test_both_refresh_routes_try_to_lock(self):
        with patch("api.refresh_forecast", return_value={"ok": True}), patch("api._lock_if_due") as lock:
            self.assertEqual(api._refresh_and_lock(), {"ok": True})
            lock.assert_called_once()
        session = api.STORE.add(fake_team())
        job = api.BackgroundJob(lambda: None, "forecast update", min_interval=0)
        with patch("api.REFRESH_JOB", job), patch("api.refresh_forecast"), patch("api.import_team", return_value=fake_team()), \
                patch("api.load_team_override"), patch("api._lock_if_due") as lock:
            TestClient(api.app).post(f"/api/team/{session}/refresh")
            settle(job)
        lock.assert_called_once()


class ResultCacheTests(unittest.TestCase):
    """T3: a cached answer only under an identical key; any input change is a new key."""

    def test_key_changes_with_every_input_and_hits_repeat(self):
        from dataclasses import replace
        from result_cache import ResultCache, cache_key
        team = fake_team()
        base = cache_key(team, "plan", weeks=4)
        self.assertEqual(base, cache_key(fake_team(), "plan", weeks=4))
        variants = [cache_key(team, "plan", weeks=5), cache_key(team, "strategy"),
                    cache_key(replace(team, bank=team.bank + 1), "plan", weeks=4),
                    cache_key(replace(team, free_transfers=team.free_transfers + 1), "plan", weeks=4),
                    cache_key(replace(team, horizon=3), "plan", weeks=4),
                    cache_key(replace(team, locked_ids={1}), "plan", weeks=4),
                    cache_key(replace(team, bench_weights=(0, 0, 0, 0)), "plan", weeks=4)]
        self.assertEqual(len(set(variants + [base])), len(variants) + 1)
        cache, calls = ResultCache(max_entries=2), []
        work = lambda: calls.append(1) or {"x": len(calls)}
        self.assertEqual(cache.compute("a", work), ({"x": 1}, False))
        self.assertEqual(cache.compute("a", work), ({"x": 1}, True))
        cache.compute("b", work), cache.compute("c", work)
        self.assertIsNone(cache.get("a"))  # oldest dropped
        cache.warm([("d", lambda: {"x": 9}), ("e", lambda: 1 / 0)]).join()
        self.assertEqual(cache.get("d")["result"], {"x": 9})
        self.assertIsNone(cache.get("e"))  # failures are left for the page to report

    def test_a_key_being_computed_is_not_computed_again(self):
        from result_cache import ResultCache
        cache, calls, started, release = ResultCache(), [], threading.Event(), threading.Event()

        def slow():
            calls.append(1)
            started.set()
            release.wait(5)
            return {"plan": 1}

        warming = cache.warm([("plan", slow)])
        started.wait(5)
        page = threading.Thread(target=lambda: cache.compute("plan", slow))
        page.start()
        release.set()
        warming.join(), page.join()
        self.assertEqual(len(calls), 1)



class FixtureTickerTests(unittest.TestCase):
    """U16: per Gameweek opponent, expected points and 60+ chance; blanks are explicit."""

    def test_squad_and_market_rows(self):
        from decision_workspace import fixture_ticker
        team = fake_team()
        weekly = team.weekly_market.copy()
        later = weekly.assign(forecast_event=6, planned_fixtures=2, opponent="A (H) + B (A)")
        later = later[~later.id.eq(3)]  # player 3 has no GW6 fixture
        team.weekly_market = pd.concat([weekly, later], ignore_index=True)
        team.market = team.market.assign(can_select=True)
        result = fixture_ticker(team, "squad")
        self.assertEqual(result["events"], [5, 6])
        three = next(p for p in result["players"] if p["id"] == 3)
        self.assertEqual(three["weeks"][1], {"event": 6, "fixtures": 0, "opponent": "Blank", "xp": 0.0, "p60": None})
        one = next(p for p in result["players"] if p["id"] == 1)
        self.assertEqual(one["weeks"][1]["fixtures"], 2)
        self.assertTrue(all(p["owned"] for p in result["players"]))
        self.assertEqual(fixture_ticker(team, "market")["players"], [])  # everyone in this market is owned


class TokenAuthTests(unittest.TestCase):
    def test_a_set_token_guards_every_route_but_health(self):
        client = TestClient(api.app)
        with patch("api.API_TOKEN", "s3cret"):
            self.assertEqual(client.get("/api/health").status_code, 200)
            self.assertEqual(client.get("/api/team/missing").status_code, 401)
            self.assertEqual(client.get("/api/team/missing", headers={"Authorization": "Bearer wrong"}).status_code, 401)
            self.assertEqual(client.get("/api/team/missing", headers={"Authorization": "Bearer s3cret"}).status_code, 404)

    def test_no_token_leaves_the_local_api_open(self):
        self.assertEqual(TestClient(api.app).get("/api/team/missing").status_code, 404)

    def test_listening_on_every_network_needs_a_token(self):
        with self.assertRaises(RuntimeError):
            api._require_token_when_exposed("0.0.0.0", "")
        api._require_token_when_exposed("0.0.0.0", "s3cret")
        api._require_token_when_exposed("127.0.0.1", "")
