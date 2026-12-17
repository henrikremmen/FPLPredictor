"""Replay of 2026-27 rounds (plan E6 with T8, E7 and E8). Diagnostics only: never counts in v1, v2 or v3.

For every finished round with an observation after the previous deadline and before its own:

- **Rows (T8).** The latest such capture's deadline rows: price, status and chance of playing come
  from that capture's own bootstrap, never from the export made after the round. A round with only a
  light fpl-data snapshot is rebuilt with ``deadline_features`` from the snapshot's bootstrap and
  fixtures; player-history values are read from a later capture but only for matches the snapshot
  already shows as finished (stated in the manifest).
- **Models (E8 skill ladder).** ``incumbent`` (the production artifact the app used at that time),
  ``refit_recipe`` (the production recipe refitted on every match that kicked off before the deadline),
  frozen challengers trained before the deadline, FPL's ``ep_next``, ``last5`` (points per match over
  the last five) and ``season_avg`` (season points so far per round).
- **Scores.** v2's cohort and weekly absolute error and pinball; the E7 decision measure on 300
  synthetic squads (best single free transfer, XI and captain).

The locked loop rounds are scored with the same ladder from their bundles (cohort from the locked
squads, so the numbers match the leaderboard). Output goes to a new ``artifacts/replay/<UTC>/``.

    python src/replay.py              # about ten minutes with the per-round refits
    python src/replay.py --no-refit   # without refit_recipe
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

import criterion_v2
from criterion_v3 import CRITERION_V3, detectable_effect
from decision_backtest import optimize_squad, synthetic_decisions, synthetic_summary
import prospective_loop as loop
from prospective_lock import digest, utc

ROOT = Path(__file__).resolve().parents[1]
SEASON = "2026-27"
PROTOCOL = "replay-v1"
KEYS = ["season", "GW", "player_id", "fixture"]
FROZEN = ["refit_20261031", "features_v2_20261106"]
LADDER = ["fpl_ep_next", "last5", "season_avg", "incumbent", "refit_recipe", *FROZEN]
POSITIONS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
OUTPUTS = lambda frame: [c for c in frame if c == "prediction" or c.startswith(("p_", "prediction_q"))]


def _snapshots(root: Path) -> list[tuple[Path, dict, pd.Timestamp]]:
    found = []
    for path in sorted((Path(root) / "fpl-data/snapshots" / SEASON).glob("*/manifest.json")):
        manifest = json.loads(path.read_text())
        if manifest.get("status") == "complete" and (path.parent / "bootstrap.json.gz").exists():
            found.append((path.parent, manifest, utc(manifest["files"]["bootstrap"]["received_at"])))
    return found


def observations(root: Path, events: list[dict]) -> list[dict]:
    """Per finished round: the latest pre-deadline capture made after the previous deadline, else the
    latest fpl-data snapshot in that interval, else nothing (the round cannot be replayed)."""
    deadlines = {int(e["id"]): utc(e["deadline_time"]) for e in events}
    snapshots = _snapshots(root)
    out = []
    for gw in sorted(int(e["id"]) for e in events if e.get("finished") and e.get("data_checked")):
        if gw - 1 not in deadlines:
            continue
        previous, deadline = deadlines[gw - 1], deadlines[gw]
        within = [s for s in snapshots if previous < s[2] < deadline]
        entry = {"GW": gw, "deadline": deadline.isoformat(), "previous_deadline": previous.isoformat(), "kind": None,
                 "checkpoints": sorted({p for s in within for p in s[1].get("capture_phases", []) if p != "daily"})}
        found = loop.forecast_capture(root, gw)
        if found and utc(found[1]["forecast_at"]) > previous:
            entry.update(kind="capture", path=str(found[0]), observed_at=found[1]["forecast_at"])
            newer = [s[2].isoformat() for s in within if s[2] > utc(found[1]["forecast_at"])]
            if newer:
                entry["newer_light_snapshot_not_used"] = newer[-1]
        elif within:
            entry.update(kind="snapshot", path=str(within[-1][0]), observed_at=within[-1][2].isoformat())
        else:
            entry["reason"] = "no capture or snapshot after the previous deadline"
        if entry["kind"]:
            entry["hours_before_deadline"] = round((deadline - utc(entry["observed_at"])).total_seconds() / 3600, 1)
        out.append(entry)
    return out


def capture_rows(snapshot: Path, gw: int) -> tuple[pd.DataFrame, list[dict]]:
    """Deadline rows the capture built from its own bootstrap, without the capture's model outputs."""
    rows = pd.read_csv(Path(snapshot) / "horizon_fixture_forecast.csv", low_memory=False)
    rows = rows[rows.GW.eq(gw)]
    return rows.drop(columns=OUTPUTS(rows)), loop._gz(Path(snapshot) / "bootstrap.json.gz")["elements"]


def snapshot_rows(snapshot: Path, gw: int, deadline: str, history_capture: Path) -> tuple[pd.DataFrame, list[dict]]:
    """T8 for a light snapshot: registry and fixtures from the snapshot, history only for matches it shows as finished."""
    from capture_fpl import normalize
    from deadline_features import build_round
    snapshot = Path(snapshot)
    manifest = json.loads((snapshot / "manifest.json").read_text())
    bootstrap, fixtures = loop._gz(snapshot / "bootstrap.json.gz"), loop._gz(snapshot / "fixtures.json.gz")
    records = {"bootstrap": manifest["files"]["bootstrap"], "fixtures": manifest["files"]["fixtures"]}
    histories = {}
    for element in bootstrap["elements"]:
        path = Path(history_capture) / f"player_{element['id']}.json.gz"
        histories[int(element["id"])] = loop._gz(path) if path.exists() else {"history": []}
        # Read later, dated at the snapshot: normalize keeps only matches the snapshot shows as finished.
        records[f"player_{element['id']}"] = {"received_at": manifest["files"]["bootstrap"]["received_at"]}
    registry, schedule, history, teams = normalize(bootstrap, fixtures, histories, records, manifest.get("season", SEASON))
    return build_round(SEASON, gw, deadline, registry, schedule, history, teams), bootstrap["elements"]


def benchmarks(rows: pd.DataFrame, elements: list[dict], gw: int, ep_next: bool = True) -> pd.DataFrame:
    """FPL's ep_next (split over the round's fixtures, as in the lock), last five matches and season average."""
    count = rows.groupby("player_id").fixture.transform("count")
    planned = rows.planned_fixture.astype(bool) if "planned_fixture" in rows else True
    season_total = pd.to_numeric(rows.total_points, errors="coerce").fillna(0)
    frames = [rows[KEYS].assign(model="last5", prediction=pd.to_numeric(rows.points_avg5, errors="coerce").fillna(0).where(planned, 0.0)),
              rows[KEYS].assign(model="season_avg", prediction=(season_total / max(gw - 1, 1) / count).where(planned, 0.0))]
    if ep_next:
        ep = {int(e["id"]): float(e.get("ep_next") or 0) for e in elements}
        frames.append(rows[KEYS].assign(model="fpl_ep_next", prediction=rows.player_id.map(ep).fillna(0) / count))
    return pd.concat(frames, ignore_index=True)


def predict(rows: pd.DataFrame, models: dict) -> pd.DataFrame:
    from capture_fpl import score_rows
    frames = []
    for name, model in models.items():
        scored = score_rows(model, rows)
        frames.append(scored[KEYS + OUTPUTS(scored)].assign(model=name))
    return pd.concat(frames, ignore_index=True)


def _market(elements: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{"player_id": int(e["id"]), "name": e.get("web_name", str(e["id"])), "team": e["team"],
                          "position": POSITIONS[e["element_type"]], "value": e["now_cost"]}
                         for e in elements if e["element_type"] in POSITIONS and e.get("can_select", True)])


def squads(predictions: pd.DataFrame, elements: list[dict]) -> pd.DataFrame:
    """Each model's legal 100m squad, as the lock freezes it (cohort rule 3)."""
    market, chosen = _market(elements), []
    for model, frame in predictions.groupby("model"):
        data = market.assign(prediction=market.player_id.map(frame.groupby("player_id").prediction.sum()).fillna(0.0))
        chosen.append(optimize_squad(data)["squad"][["player_id"]].assign(model=model))
    return pd.concat(chosen, ignore_index=True)


def score_round(predictions: pd.DataFrame, outcome: pd.DataFrame, elements: list[dict],
                selections: pd.DataFrame | None = None, count: int = 300) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Cohort errors (v2) and the synthetic-squad decision measure (E7) for one round."""
    scored = predictions.merge(outcome, on=["player_id", "fixture"], how="inner")
    selections = squads(predictions, elements) if selections is None else selections
    players = criterion_v2.cohort(predictions, selections)
    metrics = criterion_v2.round_metrics(scored, players)
    market = _market(elements)
    market["actual_points"] = market.player_id.map(outcome.groupby("player_id").target_points.sum()).fillna(0.0)
    weekly = {model: frame.groupby("player_id").prediction.sum() for model, frame in predictions.groupby("model")}
    decisions = synthetic_decisions(market, weekly, criterion_v2.synthetic_squads(elements, count))
    keys = predictions.drop_duplicates(["player_id", "fixture"])
    return metrics, decisions, {"rows": int(len(keys)), "cohort": int(len(players)),
                                "rows_without_outcome": int(len(keys) - len(keys.merge(outcome, on=["player_id", "fixture"])))}


def outcomes(root: Path, gw: int) -> pd.DataFrame:
    rows = pd.read_csv(Path(root) / "fpl-data/data" / SEASON / "gws" / f"gw{gw}.csv")
    return (rows.groupby(["element", "fixture"], as_index=False).total_points.sum()
            .rename(columns={"element": "player_id", "total_points": "target_points"}))


def compare(metrics: pd.DataFrame, decisions: pd.DataFrame, reference: str) -> list[dict]:
    """Per model against ``reference``: paired per-round Δ MAE and Δ synthetic points, block bootstrap over rounds."""
    ref = metrics[metrics.model.eq(reference)].set_index(["round", "player_id"])
    points = {row["model"]: row for row in synthetic_summary(decisions, reference, ["round"])}
    out = []
    for model, frame in metrics[metrics.model.ne(reference)].groupby("model"):
        joined = frame.set_index(["round", "player_id"]).join(ref, rsuffix="_ref", how="inner")
        per_round = (joined.abs_error - joined.abs_error_ref).groupby(level=0).mean()
        row = {"model": model, "reference": reference, "rounds": int(len(per_round)),
               "mae_diff_mean": float(per_round.mean()) if len(per_round) else None, "mae_diff_ci": None,
               "mae_sd_per_round": None, "mae_detectable_effect": None, "pinball_diff_mean": None,
               "per_round_mae_diff": {str(k): round(float(v), 4) for k, v in per_round.items()}}
        if len(per_round) >= 2:
            low, high, _ = criterion_v2._bootstrap(per_round.to_numpy(float), CRITERION_V3)
            sd = float(per_round.std(ddof=1))
            row.update(mae_diff_ci=[low, high], mae_sd_per_round=sd, mae_detectable_effect=detectable_effect(sd, len(per_round)))
        if "pinball" in joined:
            both = joined.dropna(subset=["pinball", "pinball_ref"])
            if len(both):
                row["pinball_diff_mean"] = float((both.pinball - both.pinball_ref).groupby(level=0).mean().mean())
        decision = points.get(model, {})
        row.update({f"points_{key}": decision.get(name) for key, name in (
            ("diff_mean", "mean_points_diff"), ("ci", "ci"), ("sd_per_round", "sd_per_round"),
            ("detectable_effect", "detectable_effect"), ("rounds", "rounds"))})
        out.append(row)
    order = {name: index for index, name in enumerate(LADDER)}
    return sorted(out, key=lambda r: (order.get(r["model"], len(order)), r["model"]))


def _incumbent(root: Path, observed_at) -> tuple[Path, object]:
    """The production artifact the app used at that time: from the latest capture before the observation."""
    usable = [(utc(m["forecast_at"]), m) for _, m in loop.captures(root)
              if m.get("forecast_at") and m.get("model_path") and utc(m["forecast_at"]) <= utc(observed_at)]
    manifest = max(usable, key=lambda pair: pair[0])[1]
    path = Path(manifest["model_path"])
    if digest(path) != manifest["model_sha256"]:
        raise ValueError(f"Production artifact changed since it was used: {path}")
    return path, joblib.load(path)["model"]


def frozen(root: Path, gw: int, deadline) -> tuple[dict, dict]:
    """Frozen challengers trained before ``deadline`` (registered earlier, and on earlier rounds when recorded)."""
    usable, skipped = {}, {}
    for name in FROZEN:
        spec_path = Path(root) / loop.CHALLENGERS / name / "challenger.json"
        if not spec_path.exists():
            skipped[name] = "not registered"
            continue
        spec = json.loads(spec_path.read_text())
        trained = spec.get("current_season_gameweeks") or []
        if utc(spec["registered_at"]) >= utc(deadline) or (trained and max(trained) >= gw):
            skipped[name] = f"trained after GW{gw}'s deadline"
        else:
            usable[name] = joblib.load(spec_path.parent / spec["model_file"])["model"]
    return usable, skipped


def recipe_refits(root: Path, deadlines: dict[int, str]) -> tuple[dict, dict]:
    """The production recipe refitted per round on every match that kicked off before that round's deadline."""
    from challengers import _training_data
    from market_models import _production_model
    data = _training_data(root, Path(root) / "data/processed")
    kickoff = pd.to_datetime(data.kickoff_time, utc=True)
    models, info = {}, {}
    for gw, deadline in deadlines.items():
        rows = data[data.season.ne(SEASON) | kickoff.lt(utc(deadline))]
        models[gw] = _production_model(rows, "market_hgb", include_current=True)
        current = rows[rows.season.eq(SEASON)]
        info[gw] = {"training_rows": int(len(rows)), "current_season_rows": int(len(current)),
                    "last_kickoff": str(pd.to_datetime(current.kickoff_time, utc=True).max()) if len(current) else None}
    return models, info


def round_inputs(root: Path, entry: dict) -> tuple[pd.DataFrame, list[dict]]:
    """Deadline rows and bootstrap elements for one observed round (T8); notes the source in ``entry``."""
    gw = entry["GW"]
    if entry["kind"] == "capture":
        rows, elements = capture_rows(entry["path"], gw)
        entry["odds_rows_share"] = round(float(rows.market_team_expected_goals.notna().mean()), 3) \
            if "market_team_expected_goals" in rows else 0.0
    else:
        later = min((s for s, m in loop.captures(root) if utc(m["files"]["bootstrap"]["received_at"]) > utc(entry["observed_at"])
                     and any(s.glob("player_*.json.gz"))), key=lambda s: s.name)
        rows, elements = snapshot_rows(entry["path"], gw, entry["deadline"], later)
        entry.update(odds_rows_share=0.0, history_from=str(later), caveat=(
            "Light snapshot: no odds, workload or set-piece notes. Player-history values were read from a later "
            "capture, only for matches the snapshot shows as finished; a later stat correction could leak in."))
    return rows[rows.fixture.notna()].reset_index(drop=True), elements


def incumbent_rounds(root: Path, entries: list[dict]):
    """Per observed round: (entry, rows scored by the incumbent of that time, elements, outcome). For N4."""
    from capture_fpl import score_rows
    for entry in entries:
        rows, elements = round_inputs(root, entry)
        _, model = _incumbent(root, entry["observed_at"])
        yield entry, score_rows(model, rows), elements, outcomes(root, entry["GW"])


def replay_rounds(root: Path, events: list[dict], refit: bool = True) -> tuple[list[dict], pd.DataFrame, pd.DataFrame]:
    root = Path(root)
    plan = observations(root, events)
    usable = [entry for entry in plan if entry["kind"]]
    refits, refit_info = recipe_refits(root, {e["GW"]: e["deadline"] for e in usable}) if refit else ({}, {})
    metrics, decisions = [], []
    for entry in usable:
        gw = entry["GW"]
        rows, elements = round_inputs(root, entry)
        path, incumbent = _incumbent(root, entry["observed_at"])
        models, skipped = frozen(root, gw, entry["deadline"])
        models = {"incumbent": incumbent, **({"refit_recipe": refits[gw]} if gw in refits else {}), **models}
        predictions = pd.concat([predict(rows, models), benchmarks(rows, elements, gw)], ignore_index=True)
        metric, decision, counts = score_round(predictions, outcomes(root, gw), elements)
        name = f"replay_gw{gw}"
        metrics.append(metric.assign(round=name))
        decisions.append(decision.assign(round=name))
        entry.update(counts, round=name, incumbent=str(path), models=sorted(predictions.model.unique()),
                     models_missing=skipped if refit else {**skipped, "refit_recipe": "run with --no-refit"},
                     refit_recipe=refit_info.get(gw))
    return plan, pd.concat(metrics, ignore_index=True), pd.concat(decisions, ignore_index=True)


def locked_rounds(root: Path) -> tuple[list[dict], pd.DataFrame, pd.DataFrame]:
    """The ladder on evaluated loop-v1 rounds, from the bundles (locked squads, scored outcomes)."""
    root = Path(root)
    entries, metrics, decisions = [], [], []
    for name, spec in loop.rounds(root).items():
        results = root / "artifacts/prospective_eval" / name
        if spec["protocol"] != loop.CRITERION["protocol"] or not (results / "round.json").exists():
            continue
        bundle, lock_decisions = root / "artifacts/prospective" / name, root / "artifacts/prospective" / spec["decisions"]
        manifest = json.loads((bundle / "manifest.json").read_text())
        gw = int(manifest["GW"])
        source = next(bundle / e["file"] for e in manifest["files"]
                      if str(e.get("original_path", "")).endswith("horizon_fixture_forecast.csv"))
        rows = pd.read_csv(source, low_memory=False)
        rows = rows[rows.GW.eq(gw) & rows.fixture.notna()]
        predictions = pd.read_csv(bundle / "predictions.csv")
        keep = set(LADDER) | {m for m in predictions.model.unique() if m.startswith("refit_")}
        elements = loop._gz(lock_decisions / "bootstrap.json.gz")["elements"]
        predictions = pd.concat([predictions[predictions.model.isin(keep)], benchmarks(rows, elements, gw, ep_next=False)],
                                ignore_index=True)
        scored = pd.read_csv(next((results / "forecasts").glob("*/scored_predictions.csv")))
        outcome = scored.drop_duplicates(["player_id", "fixture"])[["player_id", "fixture", "target_points"]]
        metric, decision, counts = score_round(predictions, outcome, elements, pd.read_csv(lock_decisions / "selections.csv"))
        metrics.append(metric.assign(round=name))
        decisions.append(decision.assign(round=name))
        entries.append({"GW": gw, "round": name, "models": sorted(predictions.model.unique()), **counts})
    frame = lambda parts: pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    return entries, frame(metrics), frame(decisions)


def _table(rows: list[dict]) -> list[str]:
    fmt = lambda v, spec="+.3f": "–" if v is None else format(v, spec)
    ci = lambda pair, spec="+.3f": "–" if not pair else f"{pair[0]:{spec}} … {pair[1]:{spec}}"
    lines = ["| Model | Rounds | Δ MAE | 95% CI | MDE MAE | Δ pinball | Δ points/round | 95% CI | MDE points |",
             "|---|---:|---:|---|---:|---:|---:|---|---:|"]
    lines += [f"| {r['model']} | {r['rounds']} | {fmt(r['mae_diff_mean'])} | {ci(r['mae_diff_ci'])} | "
              f"{fmt(r['mae_detectable_effect'], '.3f')} | {fmt(r['pinball_diff_mean'])} | {fmt(r['points_diff_mean'], '+.2f')} | "
              f"{ci(r['points_ci'], '+.2f')} | {fmt(r['points_detectable_effect'], '.2f')} |" for r in rows]
    return lines


def report(summary: dict) -> str:
    lines = [f"# Replay {summary['generated_at'][:10]} (`{PROTOCOL}`, diagnostics only)", "",
             "Never counts in criterion v1, v2 or v3. Δ is model − reference: negative MAE and positive points are better. "
             "Points are the E7 decision measure: mean actual points over 300 synthetic squads (best single free transfer, "
             "XI and captain), paired by squad and round. MDE is the smallest true difference found with 80% power at this "
             "many rounds. 2025-26 was used before to choose the production recipe; only 2026-27 rounds give confirmation.", ""]
    for source, title in (("replay", "Replayed rounds"), ("locked", "Locked loop rounds")):
        part = summary["sources"][source]
        lines += [f"## {title}: {', '.join(part['rounds']) or 'none'}", ""]
        for reference in ("fpl_ep_next", "incumbent"):
            lines += [f"**Against `{reference}`**", "", *_table(part["against"][reference]), ""]
    lines += ["## Rounds", "", "| GW | Source | Hours before deadline | Odds rows | Checkpoints | Missing |", "|---:|---|---:|---:|---|---|"]
    for entry in summary["rounds"]:
        missing = entry.get("reason") or ", ".join(f"{k} ({v})" for k, v in (entry.get("models_missing") or {}).items()) or "–"
        lines.append(f"| {entry['GW']} | {entry['kind'] or '–'} | {entry.get('hours_before_deadline', '–')} | "
                     f"{entry.get('odds_rows_share', '–')} | {', '.join(entry['checkpoints']) or '–'} | {missing} |")
    return "\n".join(lines) + "\n"


def run(root: Path, refit: bool = True, now=None) -> Path:
    root = Path(root)
    events = loop.latest_events(root)
    plan, metrics, decisions = replay_rounds(root, events, refit)
    locked, locked_metrics, locked_decisions = locked_rounds(root)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    output = root / "artifacts/replay" / stamp
    output.mkdir(parents=True, exist_ok=False)
    sources = {}
    for source, (m, d, entries) in {"replay": (metrics, decisions, [e for e in plan if e["kind"]]),
                                    "locked": (locked_metrics, locked_decisions, locked)}.items():
        m.to_csv(output / f"{source}_cohort_errors.csv", index=False)
        d.to_csv(output / f"{source}_synthetic_decisions.csv", index=False)
        sources[source] = {"rounds": [e["round"] for e in entries],
                           "against": {ref: compare(m, d, ref) if len(m) else [] for ref in ("fpl_ep_next", "incumbent")}}
    summary = {"generated_at": datetime.now(timezone.utc).isoformat(), "protocol": PROTOCOL, "counts_in_criteria": False,
               "season": SEASON, "bootstrap": {k: CRITERION_V3[k] for k in ("seed", "resamples", "confidence")},
               "explored_season_caveat": "2025-26 was used before to choose the recipe; confirmation comes only from 2026-27 rounds locked after registration.",
               "sources": sources, "rounds": plan, "locked_rounds": locked}
    (output / "manifest.json").write_text(json.dumps({"protocol": PROTOCOL, "rounds": plan, "locked_rounds": locked},
                                                     indent=2, default=str))
    (output / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    (output / "report.md").write_text(report(summary))
    return output


def latest_summary(root: Path) -> tuple[Path, dict] | None:
    found = sorted((Path(root) / "artifacts/replay").glob("*/summary.json"))
    return (found[-1].parent, json.loads(found[-1].read_text())) if found else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--no-refit", action="store_true", help="skip the per-round recipe refit")
    args = parser.parse_args(argv)
    print(run(args.root, refit=not args.no_refit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
