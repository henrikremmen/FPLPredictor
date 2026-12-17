"""Automatic prospective loop (plan M4): lock before the deadline, evaluate after
FPL checks the round, keep a leaderboard.

Before each deadline the production model (``incumbent``), every registered
challenger (``artifacts/challengers``) and FPL's own ``ep_next`` predict the same
player/fixture rows from the latest pre-deadline capture. The bundle and each
model's legal squad are frozen with ``prospective_lock`` / ``freeze_decisions``.
When FPL marks the round ``finished`` and ``data_checked``, every unevaluated
round is scored against a later capture and the leaderboard is rebuilt.

Nothing here changes the production model. The leaderboard only reports whether
a challenger meets the pre-registered criterion
(docs/prospective_criterion_2026-10-22.md). Locked bundles are never modified;
results go to ``artifacts/prospective_eval/``.

    python src/prospective_loop.py auto             # idempotent; run hourly
    python src/prospective_loop.py lock --event 8
    python src/prospective_loop.py evaluate
    python src/prospective_loop.py leaderboard
    python src/prospective_loop.py extend           # E3 metrics for rounds evaluated earlier
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import requests

import freeze_decisions
from challengers import CHALLENGERS, registered
from fpl_collect import API, USER_AGENT
from prospective_decisions import evaluate_decisions
from prospective_evaluation import evaluate as evaluate_forecasts
from prospective_lock import digest, freeze_forecasts, utc, verify_lock

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = "incumbent"
LOCK_WINDOW_HOURS = 30
# Saved updates (plan O6, widened 17 December 2026): every update before the deadline that is not the round's
# one loop-v1 lock. The newest one before the deadline counts in v3. Never counts in v1 or v2.
# ponytail: about 30 MB per update and superseded ones are kept; prune them if the disk fills up.
EARLY_PROTOCOL = "loop-early-v1"
EARLY_BUNDLES, EARLY_RESULTS = "artifacts/prospective_early", "artifacts/prospective_eval_early"
CRITERION = {
    "version": 1, "registered": "2026-10-22", "document": "docs/prospective_criterion_2026-10-22.md",
    "protocol": "loop-v1", "min_rounds": 8, "primary": "locked_team_points", "confidence": 0.95,
    "resamples": 10_000, "seed": 20261022, "guard": "mean weekly-points MAE difference <= 0",
}
# Rounds locked by hand before the loop existed: evaluated and shown, never counted.
LEGACY_ROUNDS = {
    "gw7_manual_20261010": {
        "protocol": "manual-2026-10-10",
        "forecasts": ["gw7_sources_20261010", "gw7_components_20261010", "gw7_injury_20261010"],
        "decisions": "gw7_decisions_with_injury_20261010",
    },
}


def _gz(path: Path):
    with gzip.open(path, "rt") as handle:
        return json.load(handle)


def captures(root: Path) -> list[tuple[Path, dict]]:
    found = []
    for path in sorted((Path(root) / "data/raw/live_fpl").glob("capture_*/manifest.json")):
        try:
            manifest = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if manifest.get("status") == "complete" and (path.parent / "bootstrap.json.gz").exists():
            found.append((path.parent, manifest))
    return found


def _deadline(snapshot: Path, event: int) -> str:
    bootstrap = _gz(snapshot / "bootstrap.json.gz")
    return next(e["deadline_time"] for e in bootstrap["events"] if int(e["id"]) == event)


def forecast_capture(root: Path, event: int) -> tuple[Path, dict] | None:
    """Latest capture with frozen forecasts for ``event`` made before its deadline."""
    usable = [(snapshot, manifest) for snapshot, manifest in captures(root)
              if manifest.get("forecast_status") == "experimental_frozen"
              and event in manifest.get("forecast_horizons", [])
              and utc(manifest["forecast_at"]) < utc(_deadline(snapshot, event))]
    return max(usable, key=lambda pair: utc(pair[1]["forecast_at"]), default=None)


def outcome_capture(root: Path, gameweek: int, deadline: str) -> Path | None:
    """Latest capture taken after the deadline in which FPL has checked the round."""
    final = []
    for snapshot, manifest in captures(root):
        record = manifest.get("files", {}).get("bootstrap", {})
        if record.get("status") != 200 or utc(record["received_at"]) <= utc(deadline):
            continue
        event = next((e for e in _gz(snapshot / "bootstrap.json.gz")["events"] if int(e["id"]) == gameweek), {})
        if event.get("finished") and event.get("data_checked"):
            final.append((utc(record["received_at"]), snapshot))
    return max(final)[1] if final else None


def _benchmark_artifact(root: Path) -> Path:
    path = Path(root) / CHALLENGERS / "fpl_ep_next" / "benchmark.json"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"name": "fpl_ep_next", "production_eligible": False,
            "description": "FPL's ep_next from the pinned bootstrap, split evenly over the player's fixtures."}, indent=2))
    return path


CUP_MAX_AGE_HOURS = 24  # a cup download older than this is refreshed (current season only) at lock


def _needs(root: Path) -> set[str]:
    specs = [json.loads(path.read_text()) for path in (Path(root) / CHALLENGERS).glob("*/challenger.json")]
    return {need for spec in specs if spec.get("active", True) for need in spec.get("needs", [])}


def _attach_cup_minutes(root: Path, snapshot: Path, features: pd.DataFrame):
    """M8 inputs: recent cup/European minutes per row, with the source files as evidence."""
    import cup_minutes
    season = str(features.season.iloc[0])
    folder = cup_minutes.latest_download(root)
    manifest = json.loads((folder / "manifest.json").read_text()) if folder else None
    if manifest is None or (utc(datetime.now(timezone.utc)) - utc(manifest["finished_at"])).total_seconds() > CUP_MAX_AGE_HOURS * 3600:
        folder = cup_minutes.download(root, {season: cup_minutes.SEASONS[season]})
        manifest = json.loads((folder / "manifest.json").read_text())
    bootstrap = _gz(snapshot / "bootstrap.json.gz")
    codes = pd.DataFrame([{"season": season, "player_id": e["id"], "code": e["code"]} for e in bootstrap["elements"]])
    kickoffs = {f["id"]: f["kickoff_time"] for f in _gz(snapshot / "fixtures.json.gz")}
    attached = cup_minutes.attach_cup_minutes(features, cup_minutes.load_appearances(folder), codes,
                                              features.fixture.map(kickoffs))
    sources = [{"path": folder / name, "received_at": record["received_at"]}
               for name, record in manifest["files"].items() if name.startswith(season + "/")]
    return attached, sources


def _has_bundle(root: Path, event: int) -> bool:
    return any((Path(root) / "artifacts/prospective").glob(f"loop_gw{event}_*/manifest.json"))


def _saved_at(bundle: str) -> pd.Timestamp:
    """Lock time from the folder name, e.g. early_gw16_20261217T183305Z."""
    return pd.to_datetime(bundle.rsplit("_", 1)[1], format="%Y%m%dT%H%M%SZ", utc=True)


def _last_saved(root: Path, event: int) -> str | None:
    """The round's newest bundle of either kind: the one v3 uses if nothing newer is saved."""
    names = [found[event] for found in (_locked_events(root), _locked_events(root, early=True)) if event in found]
    return max(names, key=_saved_at, default=None)


def lock(root: Path, event: int, early: bool = False) -> Path:
    """Freeze incumbent, challengers and FPL ep_next on identical rows, plus each model's squad.

    A round has one ``loop-v1`` lock. ``early`` saves an update to its own folder as
    often as wanted; v3 uses the last one before the deadline.
    """
    from capture_fpl import score_rows  # heavy import, only needed when locking
    root = Path(root)
    if not early and _has_bundle(root, event):
        raise ValueError(f"GW{event} is already locked; one bundle per round keeps the leaderboard honest")
    found = forecast_capture(root, event)
    if found is None:
        raise ValueError(f"No capture with frozen GW{event} forecasts before the deadline")
    snapshot, manifest = found
    model_path = Path(manifest["model_path"])
    if digest(model_path) != manifest["model_sha256"]:
        raise ValueError("Production model changed since the capture's forecasts")
    sources = []
    for record in manifest["files"].values():
        if record.get("status") != 200 or not record.get("file"):
            continue
        source = snapshot / record["file"]
        if digest(source) != record["stored_sha256"]:
            raise ValueError(f"Changed snapshot source: {source.name}")
        sources.append({"path": source, "received_at": record["received_at"]})
    features_path = snapshot / "horizon_fixture_forecast.csv"
    features = pd.read_csv(features_path, low_memory=False)
    features = features[features.GW.eq(event)].reset_index(drop=True)
    if features.empty or features.fixture.isna().any():
        raise ValueError(f"GW{event}: no rows, or blank fixtures without an identity convention")
    sources.append({"path": features_path, "received_at": manifest["forecast_at"]})
    # The capture already scored these rows with production; drop its outputs so a
    # model without probabilities or quantiles cannot inherit them.
    features = features.drop(columns=[c for c in features if c == "prediction" or c.startswith(("p_", "prediction_q"))])

    if "cup_minutes" in _needs(root):
        features, cup_sources = _attach_cup_minutes(root, snapshot, features)
        sources += cup_sources

    keys = ["season", "GW", "player_id", "fixture"]
    models = {REFERENCE: model_path, **registered(root), "fpl_ep_next": _benchmark_artifact(root)}
    frames = []
    for name, path in models.items():
        if name == "fpl_ep_next":
            continue
        scored = score_rows(joblib.load(path)["model"], features)
        frames.append(scored[keys + [c for c in scored if c == "prediction" or c.startswith(("p_", "prediction_q"))]]
                      .assign(model=name))
    bootstrap = _gz(snapshot / "bootstrap.json.gz")
    ep_next = {int(e["id"]): float(e.get("ep_next") or 0) for e in bootstrap["elements"]}
    fixtures = features.groupby("player_id").fixture.transform("count")
    frames.append(features[keys].assign(model="fpl_ep_next", prediction=features.player_id.map(ep_next).fillna(0) / fixtures))
    predictions = pd.concat(frames, ignore_index=True)
    predictions["feature_snapshot_at"] = manifest["forecast_at"]

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = (root / EARLY_BUNDLES / f"early_gw{event}_{stamp}" if early
                   else root / "artifacts/prospective" / f"loop_gw{event}_{stamp}")
    freeze_forecasts(predictions, deadline=_deadline(snapshot, event), sources=sources,
                     models=models, destination=destination)
    verify_lock(destination)
    freeze_decisions.run([destination], destination.with_name(destination.name + "_decisions"))
    return destination


def rounds(root: Path) -> dict[str, dict]:
    """Every round to evaluate: legacy hand-locked rounds and loop bundles."""
    prospective = Path(root) / "artifacts/prospective"
    found = {name: spec for name, spec in LEGACY_ROUNDS.items()
             if all((prospective / bundle).exists() for bundle in [*spec["forecasts"], spec["decisions"]])}
    for bundle in sorted(prospective.glob("loop_gw*")):
        if bundle.name.endswith("_decisions") or not (bundle / "manifest.json").exists():
            continue
        found[bundle.name] = {"protocol": CRITERION["protocol"], "forecasts": [bundle.name],
                              "decisions": bundle.name + "_decisions"}
    return found


def early_rounds(root: Path) -> dict[str, dict]:
    """The newest saved update per round. Kept apart from ``rounds`` so v1 and v2 never see them.

    Saved before the 30-hour window it is ``loop-early-v1``; inside the window it was made
    exactly like a ``loop-v1`` lock, so v3 reports it as that type.
    """
    found = {}
    for name in _locked_events(root, early=True).values():
        manifest = json.loads((Path(root) / EARLY_BUNDLES / name / "manifest.json").read_text())
        hours = (utc(manifest["deadline"]) - utc(manifest["started_at"])).total_seconds() / 3600
        found[name] = {"protocol": EARLY_PROTOCOL if hours > LOCK_WINDOW_HOURS else CRITERION["protocol"], "forecasts": [name],
                       "decisions": name + "_decisions", "bundles": EARLY_BUNDLES, "results": EARLY_RESULTS}
    return found


def _folders(root: Path, spec: dict) -> tuple[Path, Path]:
    return (Path(root) / spec.get("bundles", "artifacts/prospective"),
            Path(root) / spec.get("results", "artifacts/prospective_eval"))


def evaluate(root: Path) -> dict[str, str]:
    """Score every round FPL has checked; returns round -> evaluated/pending/done."""
    root = Path(root)
    status = {}
    for name, spec in {**rounds(root), **early_rounds(root)}.items():
        prospective, results = _folders(root, spec)
        output = results / name
        parts = [(output / "forecasts" / bundle, prospective / bundle) for bundle in spec["forecasts"]]
        decisions = (output / "decisions", prospective / spec["decisions"])
        if all((path / "report.json").exists() for path, _ in [*parts, decisions]):
            status[name] = "done"
            continue
        lock_manifest = verify_lock(prospective / spec["forecasts"][0])
        snapshot = outcome_capture(root, int(lock_manifest["GW"]), lock_manifest["deadline"])
        if snapshot is None:
            status[name] = "pending"
            continue
        for destination, bundle in parts:
            if not (destination / "report.json").exists():
                evaluate_forecasts(bundle, snapshot, destination)
        if not (decisions[0] / "report.json").exists():
            evaluate_decisions(decisions[1], snapshot, decisions[0])
        (output / "round.json").write_text(json.dumps({
            "round": name, "protocol": spec["protocol"], "GW": int(lock_manifest["GW"]),
            "deadline": lock_manifest["deadline"], "outcome_snapshot": str(snapshot)}, indent=2))
        status[name] = "evaluated"
    return status


def round_table(root: Path) -> pd.DataFrame:
    """One row per evaluated round and model."""
    rows = []
    for meta_path in sorted((Path(root) / "artifacts/prospective_eval").glob("*/round.json")):
        meta = json.loads(meta_path.read_text())
        found = {}
        for report_path in sorted((meta_path.parent / "forecasts").glob("*/report.json")):
            extended = report_path.with_name("extended.json")
            intervals = {m["model"]: m.get("interval_q10_q90") or {} for m in
                         (json.loads(extended.read_text())["metrics"] if extended.exists() else [])}
            for metric in json.loads(report_path.read_text())["metrics"]:
                found.setdefault(metric["model"], {
                    "fixture_MAE": metric["fixture_points"]["MAE"], "fixture_RMSE": metric["fixture_points"]["RMSE"],
                    "weekly_MAE": metric["weekly_points"]["MAE"], "weekly_RMSE": metric["weekly_points"]["RMSE"],
                    "brier_60plus": metric.get("minutes", {}).get("brier_60plus"),
                    "interval_coverage": intervals.get(metric["model"], {}).get("coverage"),
                    "interval_width": intervals.get(metric["model"], {}).get("mean_width"),
                })
        for metric in json.loads((meta_path.parent / "decisions" / "report.json").read_text())["metrics"]:
            if metric["model"] in found:
                found[metric["model"]].update(team_points=metric["actual_points"],
                                              captain_points=metric["captain_points_before_doubling"])
        rows += [{"round": meta["round"], "protocol": meta["protocol"], "GW": meta["GW"], "model": model, **values}
                 for model, values in found.items()]
    return pd.DataFrame(rows)


def _interval(differences: np.ndarray) -> tuple[float | None, float | None]:
    if len(differences) < 2:
        return None, None
    rng = np.random.default_rng(CRITERION["seed"])
    means = rng.choice(differences, (CRITERION["resamples"], len(differences)), replace=True).mean(axis=1)
    tail = (1 - CRITERION["confidence"]) / 2 * 100
    return float(np.percentile(means, tail)), float(np.percentile(means, 100 - tail))


def summarize(table: pd.DataFrame) -> list[dict]:
    """Per model: totals over all rounds; criterion statistics over loop-v1 rounds only."""
    if table.empty:
        return []
    reference = table[table.model.eq(REFERENCE)].set_index("round")
    summary = []
    for model, frame in table.groupby("model"):
        counted = frame[frame.protocol.eq(CRITERION["protocol"])].set_index("round")
        common = counted.index.intersection(reference.index)
        points = (counted.loc[common, "team_points"] - reference.loc[common, "team_points"]).dropna().to_numpy(float)
        mae = (counted.loc[common, "weekly_MAE"] - reference.loc[common, "weekly_MAE"]).dropna().to_numpy(float)
        low, high = _interval(points)
        row = {
            "model": model, "rounds_shown": int(len(frame)), "rounds_counted": int(len(points)),
            "team_points_total": float(frame.team_points.sum()), "weekly_MAE_mean": float(frame.weekly_MAE.mean()),
            "fixture_RMSE_mean": float(frame.fixture_RMSE.mean()),
            "team_points_diff_mean": float(points.mean()) if len(points) else None,
            "team_points_diff_ci": [low, high] if low is not None else None,
            "weekly_MAE_diff_mean": float(mae.mean()) if len(mae) else None,
            **{f"{name}_mean": (float(frame[name].mean()) if name in frame and frame[name].notna().any() else None)
               for name in ("brier_60plus", "interval_coverage", "interval_width")},
            "rounds_with_intervals": int(frame["interval_coverage"].notna().sum()) if "interval_coverage" in frame else 0,
        }
        row["criterion_met"] = bool(model != REFERENCE and len(points) >= CRITERION["min_rounds"]
                                    and low is not None and low > 0 and row["weekly_MAE_diff_mean"] <= 0)
        summary.append(row)
    return sorted(summary, key=lambda row: (row["model"] != REFERENCE, -row["team_points_total"]))


MIN_CALIBRATION_ROUNDS = 6  # plan M7: isotonic recalibration only after this many final rounds


def calibration_rows(root: Path, model: str = REFERENCE) -> pd.DataFrame:
    """Frozen playing-time probabilities and observed minutes from evaluated rounds."""
    frames = []
    for meta_path in sorted((Path(root) / "artifacts/prospective_eval").glob("*/round.json")):
        for scored in sorted((meta_path.parent / "forecasts").glob("*/scored_predictions.csv")):
            frame = pd.read_csv(scored)
            frame = frame[frame.model.eq(model)]
            if {"p_zero_minutes", "p_60plus_minutes"} <= set(frame) and len(frame):
                frames.append(frame.assign(round=meta_path.parent.name))
                break  # the reference appears in every bundle of a round; take it once
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def fit_minutes_calibration(root: Path, model: str = REFERENCE) -> Path:
    """M7: isotonic maps for P(appearance) and P(60+). Research artifact only."""
    from sklearn.isotonic import IsotonicRegression
    rows = calibration_rows(root, model)
    rounds_available = rows["round"].nunique() if len(rows) else 0
    if rounds_available < MIN_CALIBRATION_ROUNDS:
        raise ValueError(f"M7 needs {MIN_CALIBRATION_ROUNDS} evaluated rounds; {rounds_available} available")
    maps = {
        "appearance": IsotonicRegression(out_of_bounds="clip").fit(1 - rows.p_zero_minutes, rows.minutes.gt(0)),
        "60plus": IsotonicRegression(out_of_bounds="clip").fit(rows.p_60plus_minutes, rows.minutes.ge(60)),
    }
    folder = Path(root) / CHALLENGERS / f"minutes_calibration_{datetime.now(timezone.utc):%Y%m%d}"
    folder.mkdir(parents=True, exist_ok=False)
    joblib.dump({"maps": maps, "model": model, "rounds": sorted(rows["round"].unique()),
                 "production_eligible": False}, folder / "calibration.joblib")
    return folder


def secondary_table(models: list[dict]) -> str:
    """E3: secondary measures; they never decide the criterion. Rounds shown with every number."""
    fmt = lambda value, spec: "–" if value is None else format(value, spec)
    lines = ["## Secondary measures (E3; do not decide the criterion)", "",
             "| Model | Rounds | Brier 60+ | Q10–Q90 coverage (nominal 80%) | Mean Q10–Q90 width |",
             "|---|---:|---:|---:|---:|"]
    for row in models:
        lines.append(f"| {row['model']} | {row['rounds_shown']} ({row.get('rounds_with_intervals', 0)} with intervals) | "
                     f"{fmt(row.get('brier_60plus_mean'), '.3f')} | {fmt(row.get('interval_coverage_mean'), '.1%')} | "
                     f"{fmt(row.get('interval_width_mean'), '.2f')} |")
    return "\n".join(lines) + "\n\nOne or two rounds say little; see each round's extended.json for bias by position and DC band.\n\n"


def extend(root: Path) -> list[str]:
    """Write E3 extended.json for evaluated rounds that lack it (new files only)."""
    from prospective_evaluation import write_extended
    written = []
    for report in sorted((Path(root) / "artifacts/prospective_eval").glob("*/forecasts/*/report.json")):
        if report.with_name("extended.json").exists():
            continue
        bundle = Path(root) / "artifacts/prospective" / report.parent.name
        if (bundle / "manifest.json").exists():
            written.append(str(write_extended(bundle, report.parent)))
    return written


def criterion_v2_section(root: Path) -> dict:
    """E1: v2 statistics. Only bundles locked after v2's registration count; earlier ones are diagnostics."""
    import criterion_v2
    counted, diagnostic, synthetic = [], [], []
    prospective, results = Path(root) / "artifacts/prospective", Path(root) / "artifacts/prospective_eval"
    for name, spec in rounds(root).items():
        if spec["protocol"] != CRITERION["protocol"] or not (results / name / "round.json").exists():
            continue
        bundle, decisions = prospective / spec["forecasts"][0], prospective / spec["decisions"]
        rows = criterion_v2.load_round(results / name, bundle, decisions)
        (counted if criterion_v2.applies(bundle) else diagnostic).append(rows)
        cache = results / name / "synthetic_squads.csv"  # new file; deterministic seed
        if not cache.exists():
            criterion_v2.synthetic_round(bundle, decisions, results / name).to_csv(cache, index=False)
        synthetic.append(pd.read_csv(cache).assign(round=name, counted=criterion_v2.applies(bundle)))
    frame = lambda parts: pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    squads = frame(synthetic)
    squad_means = (squads.groupby(["round", "model", "counted"]).points.mean().reset_index().to_dict("records")
                   if len(squads) else [])
    document = Path(root) / criterion_v2.CRITERION_V2["document"]
    return {"criterion": criterion_v2.CRITERION_V2,
            "criterion_document_sha256": hashlib.sha256(document.read_bytes()).hexdigest() if document.exists() else None,
            "counted": criterion_v2.summarize(frame(counted)),
            "diagnostic_not_counted": criterion_v2.summarize(frame(diagnostic)), "synthetic_squads": squad_means}


def _v2_lines(section: dict) -> list[str]:
    fmt = lambda value, spec="+.3f": "–" if value is None else format(value, spec)
    lines = [f"## Criterion v2 ({section['criterion']['document']})", "",
             f"Primary challenger: `{section['criterion']['primary_challenger']}`. Counts only rounds locked after "
             f"{section['criterion']['registered']}. Δ is challenger − incumbent in weekly absolute error per cohort "
             "player (negative = better).", ""]
    for title, rows in (("Counted", section["counted"]), ("Diagnostic only, locked before v2 (not counted)",
                                                         section["diagnostic_not_counted"])):
        lines += [f"**{title}**", "", "| Model | Role | Rounds | Players/round | Δ MAE | 95% CI | Δ pinball | Holm p | Criterion |",
                  "|---|---|---:|---:|---:|---|---:|---:|---|"]
        if not rows:
            lines.append("| – | – | 0 | – | – | – | – | – | – |")
        for row in rows:
            ci = "–" if row["mae_diff_ci"] is None else f"{row['mae_diff_ci'][0]:+.3f} … {row['mae_diff_ci'][1]:+.3f}"
            lines.append(f"| {row['model']} | {row['role']} | {row['rounds']} | {row['players_per_round']:.0f} | "
                         f"{fmt(row['mae_diff_mean'])} | {ci} | {fmt(row['pinball_diff_mean'])} | "
                         f"{fmt(row['p_holm'], '.3f')} | {'met' if row['criterion_met'] else 'not met'} |")
        lines.append("")
    if section["synthetic_squads"]:
        lines += ["**Synthetic squads (secondary)**: mean actual points of 300 ownership-weighted legal squads, "
                  "each model choosing XI and captain.", "", "| Round | Model | Mean points | Counted |", "|---|---|---:|---|"]
        lines += [f"| {r['round']} | {r['model']} | {r['points']:.2f} | {'yes' if r['counted'] else 'no'} |"
                  for r in section["synthetic_squads"]]
        lines.append("")
    return lines


def criterion_v3_section(root: Path) -> dict:
    """E5: v3 statistics over one bundle per round (the last before the deadline), loop-v1 or loop-early-v1."""
    import criterion_v2
    import criterion_v3
    entries = []
    for name, spec in {**rounds(root), **early_rounds(root)}.items():
        if spec["protocol"] not in criterion_v3.CRITERION_V3["protocols"]:
            continue
        prospective, results = _folders(root, spec)
        manifest = json.loads((prospective / name / "manifest.json").read_text())
        entries.append({"round": name, "GW": int(manifest["GW"]), "protocol": spec["protocol"],
                        "started_at": manifest["started_at"], "bundle": prospective / name,
                        "decisions": prospective / spec["decisions"], "results": results / name})
    chosen = criterion_v3.select_bundles(entries)
    for entry in chosen:
        entry["evaluated"] = (entry["results"] / "round.json").exists()
    rows = [criterion_v2.load_round(e["results"], e["bundle"], e["decisions"]) for e in chosen
            if e["counted"] and e["evaluated"]]
    document = Path(root) / criterion_v3.CRITERION_V3["document"]
    return {"criterion": criterion_v3.CRITERION_V3,
            "criterion_document_sha256": hashlib.sha256(document.read_bytes()).hexdigest() if document.exists() else None,
            "counted": criterion_v3.summarize(pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()),
            "bundles": [{key: e[key] for key in ("GW", "round", "protocol", "started_at", "counted", "evaluated")}
                        for e in chosen]}


def _v3_lines(section: dict) -> list[str]:
    fmt = lambda value, spec="+.3f": "–" if value is None else format(value, spec)
    criterion, rule = section["criterion"], section["criterion"]["refit_rule"]
    lines = [f"## Criterion v3 ({criterion['document']})", "",
             f"Registered {criterion['registered']}. Counts `loop-v1` and `loop-early-v1` bundles from "
             f"GW{criterion['first_event']}, one per round (the last before the deadline). Same cohort and measure as v2. "
             f"Maintenance refit (`{rule['prefix']}*`): at least {rule['min_rounds']} rounds, upper 95% bound of Δ MAE below "
             f"{rule['mae_margin']:+.3f} and Δ pinball below {rule['pinball_margin']:+.3f}.", "",
             "| Model | Role | Rounds | Δ MAE | 95% CI | Δ pinball | Holm p | Criterion | Refit rule |",
             "|---|---|---:|---:|---|---:|---:|---|---|"]
    if not section["counted"]:
        lines.append("| – | – | 0 | – | – | – | – | – | – |")
    for row in section["counted"]:
        ci = "–" if row["mae_diff_ci"] is None else f"{row['mae_diff_ci'][0]:+.3f} … {row['mae_diff_ci'][1]:+.3f}"
        refit = "–" if row["refit_rule_met"] is None else ("met" if row["refit_rule_met"] else "not met")
        lines.append(f"| {row['model']} | {row['role']} | {row['rounds']} | {fmt(row['mae_diff_mean'])} | {ci} | "
                     f"{fmt(row['pinball_diff_mean'])} | {fmt(row['p_holm'], '.3f')} | "
                     f"{'met' if row['criterion_met'] else 'not met'} | {refit} |")
    lines += ["", "**Bundle per round**", "", "| GW | Bundle | Type | Counts in v3 | Evaluated |", "|---:|---|---|---|---|"]
    lines += [f"| {b['GW']} | {b['round']} | {b['protocol']} | {'yes' if b['counted'] else 'no'} | "
              f"{'yes' if b['evaluated'] else 'no'} |" for b in section["bundles"]]
    return lines + [""]


LADDER_FIELDS = ("model", "rounds", "points_diff_mean", "points_ci", "mae_diff_mean", "mae_diff_ci")


def skill_ladder(root: Path) -> dict | None:
    """E8: every model against FPL's ep_next per round, from the newest replay (src/replay.py). Diagnostics only."""
    found = sorted((Path(root) / "artifacts/replay").glob("*/summary.json"))
    if not found:
        return None
    summary = json.loads(found[-1].read_text())
    return {"replay_folder": str(found[-1].parent.relative_to(root)), "generated_at": summary["generated_at"],
            "reference": "fpl_ep_next", "explored_season_caveat": summary.get("explored_season_caveat"),
            "sources": {source: {"rounds": part["rounds"],
                                 "rows": [{k: row.get(k) for k in LADDER_FIELDS} for row in part["against"]["fpl_ep_next"]]}
                        for source, part in summary["sources"].items()}}


def _ladder_lines(ladder: dict | None) -> list[str]:
    if not ladder:
        return ["## Skill ladder (E8)", "", "No replay yet: run `python src/replay.py`.", ""]
    ci = lambda pair, spec: "–" if not pair else f"{pair[0]:{spec}} … {pair[1]:{spec}}"
    fmt = lambda value, spec: "–" if value is None else format(value, spec)
    lines = ["## Skill ladder (E8; diagnostics, never counted)", "",
             f"From `{ladder['replay_folder']}`. Points: mean actual points per round over 300 synthetic squads (best single "
             "free transfer, XI and captain) against `fpl_ep_next`; positive is better. Δ MAE: cohort weekly absolute error "
             "against `fpl_ep_next`; negative is better.", ""]
    for source, title in (("locked", "Locked loop rounds"), ("replay", "Replayed rounds")):
        part = ladder["sources"].get(source, {"rounds": [], "rows": []})
        lines += [f"**{title}** ({len(part['rounds'])} rounds)", "",
                  "| Model | Rounds | Points vs ep_next/round | 95% CI | Δ MAE vs ep_next | 95% CI |", "|---|---:|---:|---|---:|---|"]
        lines += [f"| {r['model']} | {r['rounds']} | {fmt(r['points_diff_mean'], '+.2f')} | {ci(r['points_ci'], '+.2f')} | "
                  f"{fmt(r['mae_diff_mean'], '+.3f')} | {ci(r['mae_diff_ci'], '+.3f')} |" for r in part["rows"]]
        lines.append("")
    return lines


def leaderboard(root: Path) -> dict:
    output = Path(root) / "artifacts/prospective_eval"
    output.mkdir(parents=True, exist_ok=True)
    table = round_table(root)
    table.to_csv(output / "leaderboard_rounds.csv", index=False)
    criterion_text = (Path(root) / CRITERION["document"])
    result = {"generated_at": datetime.now(timezone.utc).isoformat(), "criterion": CRITERION,
              "criterion_document_sha256": hashlib.sha256(criterion_text.read_bytes()).hexdigest()
              if criterion_text.exists() else None,
              "production_change": "never automatic; see criterion document", "models": summarize(table)}
    calibration = calibration_rows(root)
    result["minutes_calibration"] = {"rounds": int(calibration["round"].nunique()) if len(calibration) else 0,
                                     "needed": MIN_CALIBRATION_ROUNDS}
    result["criterion_v2"] = criterion_v2_section(root)
    result["criterion_v3"] = criterion_v3_section(root)
    result["skill_ladder"] = skill_ladder(root)
    (output / "leaderboard.json").write_text(json.dumps(result, indent=2, default=str))
    lines = ["| Model | Rounds (counted) | Team points | Δ team pts/round | 95% CI | Weekly MAE | Δ MAE | Criterion |",
             "|---|---:|---:|---:|---|---:|---:|---|"]
    fmt = lambda value: "–" if value is None else f"{value:+.2f}"
    for row in result["models"]:
        ci = "–" if row["team_points_diff_ci"] is None else f"{row['team_points_diff_ci'][0]:+.2f} … {row['team_points_diff_ci'][1]:+.2f}"
        lines.append(f"| {row['model']} | {row['rounds_shown']} ({row['rounds_counted']}) | {row['team_points_total']:.0f} | "
                     f"{fmt(row['team_points_diff_mean'])} | {ci} | {row['weekly_MAE_mean']:.3f} | "
                     f"{fmt(row['weekly_MAE_diff_mean'])} | {'met' if row['criterion_met'] else 'not met'} |")
    (output / "leaderboard.md").write_text(
        f"# Prospective leaderboard\n\nGenerated {result['generated_at']}. Criterion v{CRITERION['version']} "
        f"({CRITERION['document']}); only `{CRITERION['protocol']}` rounds count. "
        "The loop never changes the production model. 2025-26 was used before to choose the production recipe; confirmation comes only from 2026-27 rounds locked after a criterion was registered.\n\n" + "\n".join(lines) + "\n\n"
        + secondary_table(result["models"]) + "\n".join(_v2_lines(result["criterion_v2"])) + "\n"
        + "\n".join(_v3_lines(result["criterion_v3"])) + "\n" + "\n".join(_ladder_lines(result["skill_ladder"])) + "\n" +
        f"Playing-time calibration (M7): {result['minutes_calibration']['rounds']} of "
        f"{MIN_CALIBRATION_ROUNDS} evaluated rounds needed.\n")
    return result


FIRST_LOOP_EVENT = 8  # the loop started with GW8; earlier rounds were never its job


def _locked_events(root: Path, early: bool = False) -> dict[int, str]:
    """Round -> bundle: the loop-v1 lock, or with ``early`` the newest saved update."""
    found = {}
    folder, prefix = (EARLY_BUNDLES, "early") if early else ("artifacts/prospective", "loop")
    for path in sorted((Path(root) / folder).glob(f"{prefix}_gw*_*/manifest.json")):
        event = path.parent.name.split("_")[1][2:]
        if event.isdigit() and not path.parent.name.endswith("_decisions") and (early or int(event) not in found):
            found[int(event)] = path.parent.name
    return found


def status(root: Path, events: list[dict], now=None) -> dict:
    """Lock window for the next deadline (plan O2) and rounds the loop never locked.

    ``events`` comes from any bootstrap; the next round is the first deadline
    after ``now`` rather than FPL's ``is_next``, so an old capture still works.
    """
    now = utc(now or datetime.now(timezone.utc))
    locked, early = _locked_events(root), _locked_events(root, early=True)
    upcoming = sorted((e for e in events if utc(e["deadline_time"]) > now), key=lambda e: utc(e["deadline_time"]))
    passed = sorted(int(e["id"]) for e in events if utc(e["deadline_time"]) <= now
                    and int(e["id"]) >= FIRST_LOOP_EVENT and int(e["id"]) not in locked)
    result = {"event": None, "deadline": None, "hours_to_deadline": None, "window_opens_at": None,
              "window_open": False, "locked": False, "lock_bundle": None, "early_bundle": None, "saved_at": None,
              "missed_locks": [e for e in passed if e not in early],
              "early_only": [e for e in passed if e in early],  # O6: saved for v3, not for v1 or v2
              "window_hours": LOCK_WINDOW_HOURS}
    if upcoming:
        event, deadline = int(upcoming[0]["id"]), utc(upcoming[0]["deadline_time"])
        hours = (deadline - now).total_seconds() / 3600
        result.update(event=event, deadline=deadline.isoformat(), hours_to_deadline=round(hours, 2),
                      window_opens_at=(deadline - pd.Timedelta(hours=LOCK_WINDOW_HOURS)).isoformat(),
                      window_open=hours <= LOCK_WINDOW_HOURS, locked=event in locked,
                      lock_bundle=locked.get(event), early_bundle=early.get(event))
        saved = _last_saved(root, event)
        result["saved_at"] = _saved_at(saved).isoformat() if saved else None
    result["status_line"] = _status_line(result)
    return result


def _status_line(s: dict) -> str:
    """O7: the one line `update.sh` ends with and This week shows."""
    when = lambda iso: pd.Timestamp(iso).strftime("%d %b %H:%M UTC")
    if s["event"] is None:
        head = "no upcoming deadline"
    elif s["saved_at"]:
        head = f"GW{s['event']} is saved from the update {when(s['saved_at'])}; the last update before {when(s['deadline'])} counts"
    else:
        head = f"GW{s['event']} is not saved yet; run an update before {when(s['deadline'])}"
    rounds_text = lambda events: ", ".join(f"GW{e}" for e in events)
    lost = f"Lost rounds: {rounds_text(s['missed_locks'])}" if s["missed_locks"] else "No lost rounds"
    return f"Lock status: {head}. {lost}."


def latest_events(root: Path) -> list[dict]:
    """Events from the newest capture's bootstrap; no network."""
    found = captures(root)
    return _gz(found[-1][0] / "bootstrap.json.gz")["events"] if found else []


def lock_status(root: Path, now=None) -> str:
    return status(root, latest_events(root), now)["status_line"]


def shadow_rounds(root: Path, now) -> list[str]:
    """E2: lock every shadow season whose next round is locked here, score rounds with outcomes."""
    import shadow_season
    done = []
    for base in sorted((Path(root) / "artifacts/shadow_season").glob("*_*")):
        season, team = base.name.rsplit("_", 1)
        for state in sorted(base.glob("state_gw*.json")):
            event = int(state.stem.split("gw")[1])
            locked, scored = base / f"lock_gw{event}.json", base / f"score_gw{event}.json"
            try:
                if not locked.exists() and any((Path(root) / "artifacts/prospective").glob(f"loop_gw{event}_*/manifest.json")):
                    shadow_season.lock(root, season, int(team), event, now)
                    done.append(f"locked {base.name} GW{event}")
                elif locked.exists() and not scored.exists():
                    shadow_season.score(root, season, int(team), event)
                    done.append(f"scored {base.name} GW{event}")
            except ValueError as exc:  # deadline passed or outcomes not exported yet
                done.append(f"skipped {base.name} GW{event}: {exc}")
    return done


def auto(root: Path, now=None, run_capture=None) -> dict:
    """Save the next round's forecasts (every update, the last one counts), refresh outcomes, evaluate, rebuild the leaderboard."""
    root = Path(root)
    now = utc(now or datetime.now(timezone.utc))
    if run_capture is None:
        from capture_fpl import run as run_capture
    response = requests.get(API + "bootstrap-static/", timeout=(10, 35), headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    events = response.json()["events"]
    result = {"locked": None, "captured": []}
    upcoming = next((e for e in events if e.get("is_next")), None)
    if upcoming:
        deadline, event = utc(upcoming["deadline_time"]), int(upcoming["id"])
        hours = (deadline - now).total_seconds() / 3600
        locked = any((Path(root) / "artifacts/prospective").glob(f"loop_gw{event}_*/manifest.json"))
        if 0 < hours <= LOCK_WINDOW_HOURS and not locked:
            found = forecast_capture(root, event)
            if found is None or (deadline - utc(found[1]["forecast_at"])).total_seconds() / 3600 > LOCK_WINDOW_HOURS:
                run_capture(root, "loop")
                result["captured"].append("loop")
            result["locked"] = str(lock(root, event))
        elif hours > 0:
            # Save this update unless the newest forecasts are already saved: the last one before the deadline counts in v3.
            try:
                previous = max((utc(e["deadline_time"]) for e in events if utc(e["deadline_time"]) <= now), default=None)
                found = forecast_capture(root, event)
                if found is None or (previous is not None and utc(found[1]["forecast_at"]) <= previous):
                    run_capture(root, "early")
                    result["captured"].append("early")
                    found = forecast_capture(root, event)
                saved = _last_saved(root, event)
                if found is None or saved is None or utc(found[1]["forecast_at"]) > _saved_at(saved):
                    result["locked_early"] = str(lock(root, event, early=True))
            except ValueError as exc:  # never stop the evaluation for it
                result["early_error"] = str(exc)
    checked = {int(e["id"]) for e in events if e.get("finished") and e.get("data_checked")}
    for name, spec in {**rounds(root), **early_rounds(root)}.items():
        prospective, results = _folders(root, spec)
        manifest = json.loads((prospective / spec["forecasts"][0] / "manifest.json").read_text())
        done = (results / name / "round.json").exists()
        if not done and int(manifest["GW"]) in checked and outcome_capture(root, int(manifest["GW"]), manifest["deadline"]) is None:
            run_capture(root, "outcomes")
            result["captured"].append("outcomes")
            break
    result["evaluation"] = evaluate(root)
    result["shadow_season"] = shadow_rounds(root, now)
    result["leaderboard"] = [(row["model"], row["rounds_shown"], row["criterion_met"]) for row in leaderboard(root)["models"]]
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["auto", "lock", "evaluate", "leaderboard", "extend", "status"])
    parser.add_argument("--event", type=int)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    if args.command == "status":  # O7: one plain line, from the newest capture
        print(lock_status(args.root))
        return 0
    if args.command == "lock":
        if args.event is None:
            parser.error("lock needs --event")
        result = {"locked": str(lock(args.root, args.event))}
    elif args.command == "evaluate":
        result = evaluate(args.root)
    elif args.command == "leaderboard":
        result = leaderboard(args.root)
    elif args.command == "extend":
        result = {"written": extend(args.root), "leaderboard": leaderboard(args.root)["generated_at"]}
    else:
        result = auto(args.root)
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
