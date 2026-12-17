"""N4 on the replayed 2026-27 rounds (src/replay.py): interval calibration (M25) and big-scorer probability (M24).

**M25.** The incumbent's Q50–Q10 and Q90–Q50 distances are scaled per position and availability group
(``doubtful`` = chance of playing below 100, else ``fit``). Each round's scales are fitted only on
earlier replayed rounds (forward in time); the first round stays as it is. Expected points and Q50 are
never touched. Goal: 80% ± 4 pp Q10–Q90 coverage for regular starters (``minutes_avg5`` ≥ 60, as in
the quantile report) and pinball no worse. Met → registered as challenger ``interval_cal_<date>`` on
top of the current production model.

**M24.** P(points ≥ 10) per player and round, (a) from the incumbent's quantiles via
``point_distribution``'s piecewise-linear distribution and (b) from an HGB classifier on the
production features, trained on 2020-21 to 2025-26 only. Brier against the base rate and a
calibration table. Captain test on 300 synthetic squads per round (XI from expected points):
captain by expected points, by each probability, the hindsight ceiling and the most-owned floor.
Registered only if captain points rise (95% interval above zero); otherwise a documented negative.

    python src/uncertainty_replay.py              # artifacts/uncertainty_replay/<UTC>/
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
LEVELS = ("prediction_q10", "prediction_q50", "prediction_q90")
MIN_ROWS = 50
THRESHOLD = 10
TARGET_COVERAGE, TOLERANCE = 0.80, 0.04


# ---- M25 -------------------------------------------------------------------------------------------

def groups(rows: pd.DataFrame) -> pd.Series:
    chance = pd.to_numeric(rows.get("chance_of_playing_next_round"), errors="coerce")
    return rows.position.astype(str) + "/" + np.where(chance.lt(100), "doubtful", "fit")


def fit_scales(frame: pd.DataFrame) -> dict:
    """90th percentile of the outcome's distance beyond Q50, in units of Q50–Q10 (below) and Q90–Q50 (above).

    Groups with fewer than MIN_ROWS usable rows fall back to their position, then to all rows, then to 1.
    """
    q10, q50, q90 = (frame[c].to_numpy(float) for c in LEVELS)
    y = frame.target_points.to_numpy(float)
    keys, position = groups(frame).to_numpy(), frame.position.astype(str).to_numpy()

    def scale(mask, width, beyond):
        usable = mask & (width > 0)
        return float(np.quantile(beyond[usable] / width[usable], 0.9)) if usable.sum() >= MIN_ROWS else None

    scales = {}
    for side, width, beyond in (("low", q50 - q10, q50 - y), ("high", q90 - q50, y - q50)):
        overall = scale(np.ones(len(y), bool), width, beyond) or 1.0
        for key in sorted(set(keys)) + sorted(set(position)):
            mask = (keys == key) if "/" in key else (position == key)
            scales[(key, side)] = scale(mask, width, beyond)
        scales[("all", side)] = overall
    return scales


def apply_scales(frame: pd.DataFrame, scales: dict | None) -> np.ndarray:
    q = frame[list(LEVELS)].to_numpy(float).copy()
    if not scales:
        return q
    keys, position = groups(frame).to_numpy(), frame.position.astype(str).to_numpy()
    for side, column, sign in (("low", 0, -1), ("high", 2, 1)):
        factor = np.array([scales.get((k, side)) or scales.get((p, side)) or scales[("all", side)]
                           for k, p in zip(keys, position)])
        q[:, column] = q[:, 1] + sign * factor * np.abs(q[:, column] - q[:, 1])
    return q


class IntervalCalibrated:
    """M25 policy: the base model with its Q10 and Q90 moved by fixed per-group scales. Expected points unchanged."""

    def __init__(self, base, scales: dict):
        self.base, self.scales = base, scales

    def predict(self, data):
        return self.base.predict(data)

    def probabilities(self, data):
        method = getattr(self.base, "probabilities", None)
        return method(data) if callable(method) else None

    def quantiles(self, data):
        raw = self.base.quantiles(data)
        if raw is None:
            return None
        frame = pd.DataFrame(raw, columns=list(LEVELS), index=data.index).assign(position=data.position,
                                                                                    chance_of_playing_next_round=data.get("chance_of_playing_next_round"))
        return apply_scales(frame, self.scales)


def interval_metrics(frame: pd.DataFrame, q: np.ndarray) -> dict:
    from criterion_v2 import pinball
    y = frame.target_points.to_numpy(float)
    inside = (y >= q[:, 0]) & (y <= q[:, 2])
    starters = frame.minutes_avg5.ge(60).to_numpy()
    return {"coverage_all": float(inside.mean()), "coverage_starters": float(inside[starters].mean()),
            "pinball": float(pinball(y, q).mean()), "pinball_starters": float(pinball(y[starters], q[starters]).mean()),
            "mean_width_starters": float((q[starters, 2] - q[starters, 0]).mean()), "rows": int(len(y)), "starters": int(starters.sum())}


def calibrate_forward(rounds: list[pd.DataFrame]) -> tuple[list[dict], dict]:
    """Per round: metrics before and after, scales fitted on earlier rounds only. Rounds without history are skipped."""
    per_round, before, after = [], [], []
    for index, frame in enumerate(rounds):
        if index == 0:
            continue
        scales = fit_scales(pd.concat(rounds[:index], ignore_index=True))
        q = apply_scales(frame, scales)
        b, a = interval_metrics(frame, frame[list(LEVELS)].to_numpy(float)), interval_metrics(frame, q)
        per_round.append({"GW": int(frame.GW.iloc[0]), "before": b, "after": a})
        before.append(frame)
        after.append(frame.assign(prediction_q10=q[:, 0], prediction_q90=q[:, 2]))
    pooled = lambda parts: interval_metrics(pd.concat(parts, ignore_index=True), pd.concat(parts, ignore_index=True)[list(LEVELS)].to_numpy(float))
    total = {"before": pooled(before), "after": pooled(after)} if before else {}
    if total:
        coverage = total["after"]["coverage_starters"]
        total["goal_met"] = bool(abs(coverage - TARGET_COVERAGE) <= TOLERANCE
                                 and total["after"]["pinball"] <= total["before"]["pinball"])
    return per_round, total


# ---- M24 -------------------------------------------------------------------------------------------

def distribution_probability(rows: pd.DataFrame) -> pd.Series:
    """P(round points ≥ 10) per player from each fixture's piecewise-linear distribution; a double round
    counts either fixture reaching 10 (ponytail: ignores the sum of two smaller hauls)."""
    from point_distribution import _KNOT_P, _knots
    knots = _knots(*(rows[c].to_numpy(float) for c in LEVELS))
    below = np.array([np.interp(THRESHOLD, k + np.arange(5) * 1e-9, _KNOT_P) for k in knots])
    miss = pd.Series(below, index=rows.index).groupby(rows.player_id.to_numpy()).prod()
    return 1 - miss


class BigScorerModel:
    """M24 (b): HGB classifier for points ≥ 10 on the production features."""

    def fit(self, train: pd.DataFrame):
        from sklearn.ensemble import HistGradientBoostingClassifier
        from improved_models import EXTRA
        from model_experiments import FEATURE_SETS, build_model
        pipeline, self.cols, _ = build_model("hgb", train, FEATURE_SETS["context"] + EXTRA, 15)
        self.prep = pipeline.named_steps["preprocess"]
        self.model = HistGradientBoostingClassifier(max_iter=150, learning_rate=.06, max_leaf_nodes=15,
                                                    l2_regularization=5., early_stopping=False, random_state=42)
        self.model.fit(self.prep.fit_transform(train[self.cols]), train.target_points.ge(THRESHOLD))
        self.base_rate = train.groupby("position").target_points.apply(lambda s: float(s.ge(THRESHOLD).mean())).to_dict()
        return self

    def probability(self, rows: pd.DataFrame) -> pd.Series:
        p = self.model.predict_proba(self.prep.transform(rows[self.cols]))[:, 1]
        return 1 - pd.Series(1 - p, index=rows.index).groupby(rows.player_id.to_numpy()).prod()


def train_big_scorer(root: Path) -> BigScorerModel:
    import uncertainty_replay  # pickle by module path, also when run as a script
    from improved_models import enrich
    from model_experiments import load_data
    data = enrich(load_data(root)[0])
    return uncertainty_replay.BigScorerModel().fit(data[data.season.ne("2026-27")])


def brier(table: pd.DataFrame, columns: list[str]) -> dict:
    """Brier per source on the player-rounds every source covers, so the numbers compare."""
    common = table.dropna(subset=columns)
    y = common.hit.to_numpy(float)
    return {"player_rounds": int(len(common)), **{c: float(np.mean((common[c].to_numpy(float) - y) ** 2)) for c in columns}}


def calibration_table(table: pd.DataFrame, column: str, bins=(0, .02, .05, .1, .2, .3, 1.0)) -> list[dict]:
    cut = pd.cut(table[column], bins, include_lowest=True)
    grouped = table.groupby(cut, observed=True).agg(players=("hit", "size"), predicted=(column, "mean"), observed=("hit", "mean"))
    return [{"bin": str(k), **{c: (int(v) if c == "players" else round(float(v), 4)) for c, v in row.items()}}
            for k, row in grouped.iterrows()]


def captain_points(table: pd.DataFrame, elements: list[dict], count: int = 300) -> pd.DataFrame:
    """Per synthetic squad: actual points of the captain chosen by each rule, from an XI picked on expected points."""
    from criterion_v2 import synthetic_squads
    from decision_backtest import POSITION_INDEX, best_xi
    data = table.set_index("player_id")
    rules = {"expected_points": "prediction", "p10_distribution": "p_distribution", "p10_hgb": "p_hgb",
             "ceiling_hindsight": "actual", "floor_most_owned": "owned"}
    out = []
    for squad_index, squad in enumerate(synthetic_squads(elements, count)):
        players = data.reindex(squad)
        positions = players.position.map(POSITION_INDEX).to_numpy()
        xi = players[best_xi(positions, players.prediction.fillna(0).to_numpy(float))]
        for rule, column in rules.items():
            if players[column].isna().all():
                continue  # e.g. no quantiles from this round's incumbent
            captain = xi[column].fillna(-1).idxmax()
            out.append({"squad": squad_index, "rule": rule, "captain": int(captain), "points": float(xi.actual.fillna(0)[captain])})
    return pd.DataFrame(out)


def captain_summary(points: pd.DataFrame) -> list[dict]:
    from criterion_v2 import _bootstrap
    from criterion_v3 import CRITERION_V3, detectable_effect
    per = points.groupby(["round", "rule"]).points.mean().unstack()
    out = []
    for rule in per.columns:
        diff = (per[rule] - per["expected_points"]).dropna()
        row = {"rule": rule, "rounds": int(len(diff)), "mean_captain_points": float(per[rule].dropna().mean()),
               "diff_vs_expected_points": float(diff.mean()), "ci": None, "detectable_effect": None}
        if rule != "expected_points" and len(diff) >= 2:
            low, high, _ = _bootstrap(diff.to_numpy(float), CRITERION_V3)
            row.update(ci=[low, high], detectable_effect=detectable_effect(float(diff.std(ddof=1)), len(diff)))
        out.append(row)
    return out


# ---- run -------------------------------------------------------------------------------------------

def register_interval_policy(root: Path, scales: dict, evidence: dict) -> Path:
    import joblib
    import uncertainty_replay
    from capture_fpl import select_model_path
    from challengers import _save
    base_path = select_model_path(root)
    base = joblib.load(base_path)["model"]
    name = f"interval_cal_{datetime.now(timezone.utc):%Y%m%d}"
    return _save(root, name, uncertainty_replay.IntervalCalibrated(base, scales), "production+interval_calibration",
                 plan_item="M25", base_model=str(base_path), scales={f"{k}|{s}": v for (k, s), v in scales.items()},
                 description="Production model with Q10 and Q90 rescaled per position and availability group; expected points unchanged.",
                 evidence=evidence)


def run(root: Path, register: bool = True) -> Path:
    import prospective_loop as loop
    import replay
    root = Path(root)
    found = replay.latest_summary(root)
    if not found:
        raise FileNotFoundError("Run src/replay.py first")
    folder, summary = found
    entries = [e for e in summary["rounds"] if e.get("kind")]
    classifier = train_big_scorer(root)
    interval_rounds, probability_rows, captains, without_quantiles = [], [], [], []
    for entry, scored, elements, outcome in replay.incumbent_rounds(root, entries):
        frame = scored.merge(outcome, on=["player_id", "fixture"], how="inner")
        quantiles = all(c in frame for c in LEVELS)
        if quantiles:
            interval_rounds.append(frame)
        else:
            without_quantiles.append(entry["GW"])
        owned = {int(e["id"]): float(e.get("selected_by_percent") or 0) for e in elements}
        table = (frame.groupby("player_id").agg(position=("position", "first"), prediction=("prediction", "sum"))
                 .assign(p_distribution=distribution_probability(frame) if quantiles else np.nan, p_hgb=classifier.probability(frame)))
        actual = outcome.groupby("player_id").target_points.sum()
        table = table.assign(actual=actual.reindex(table.index), hit=actual.reindex(table.index).ge(THRESHOLD),
                             owned=table.index.map(owned)).reset_index()
        table["base_rate"] = table.position.map(classifier.base_rate)
        probability_rows.append(table.assign(GW=entry["GW"]))
        # Captain test on all selectable players: unknown outcome counts as zero points.
        everyone = pd.DataFrame({"player_id": [int(e["id"]) for e in elements],
                                 "position": [replay.POSITIONS.get(e["element_type"]) for e in elements]})
        market = everyone.merge(table.drop(columns="position"), on="player_id", how="left")
        captains.append(captain_points(market.assign(owned=market.player_id.map(owned)), elements).assign(round=entry["GW"]))
    per_round, total = calibrate_forward(interval_rounds)
    probabilities = pd.concat(probability_rows, ignore_index=True)
    points = pd.concat(captains, ignore_index=True)
    captain = captain_summary(points)
    best = {r["rule"]: r for r in captain}
    raises = {rule: bool(best[rule]["ci"] and best[rule]["ci"][0] > 0) for rule in ("p10_distribution", "p10_hgb")}
    result = {"generated_at": datetime.now(timezone.utc).isoformat(), "replay_folder": str(folder.relative_to(root)),
              "counts_in_criteria": False, "rounds": [e["GW"] for e in entries],
              "explored_season_caveat": summary.get("explored_season_caveat"),
              "rounds_without_incumbent_quantiles": without_quantiles,
              "M25": {"per_round": per_round, "total": total, "goal": f"{TARGET_COVERAGE:.0%} ± {TOLERANCE * 100:.0f} pp starters, pinball no worse"},
              "M24": {"players": int(len(probabilities)), "hits": int(probabilities.hit.sum()),
                      "brier": brier(probabilities, ["p_distribution", "p_hgb", "base_rate"]),
                      "calibration": {c: calibration_table(probabilities, c) for c in ("p_distribution", "p_hgb")},
                      "captain": captain, "captain_points_raised": raises}}
    output = root / "artifacts/uncertainty_replay" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output.mkdir(parents=True, exist_ok=False)
    if register and total.get("goal_met"):
        scales = fit_scales(pd.concat(interval_rounds, ignore_index=True))
        result["M25"]["registered"] = str(register_interval_policy(root, scales, {"replay": result["replay_folder"], **total}))
    else:
        result["M25"]["registered"] = None
    result["M24"]["registered"] = None  # a captain policy is registered only when captain_points_raised; see the report
    probabilities.to_csv(output / "big_scorer_probabilities.csv", index=False)
    points.to_csv(output / "captain_points.csv", index=False)
    (output / "summary.json").write_text(json.dumps(result, indent=2, default=str))
    (output / "report.md").write_text(report(result))
    return output


def report(result: dict) -> str:
    m25, m24 = result["M25"], result["M24"]
    pct = lambda v: f"{v:.1%}"
    lines = [f"# Uncertainty on replayed rounds ({result['generated_at'][:10]}, diagnostics)", "",
             f"From `{result['replay_folder']}`, incumbent of each round, GW {', '.join(map(str, result['rounds']))}; "
             f"incumbent without quantiles (left out of M25 and the distribution probability): GW {', '.join(map(str, result['rounds_without_incumbent_quantiles'])) or 'none'}. "
             "Never counts in v1–v3. 2025-26 was used before; confirmation only from 2026-27 rounds locked after registration.", "",
             f"## M25 interval calibration (goal {m25['goal']})", "",
             "| GW | Coverage starters before → after | Coverage all before → after | Pinball before → after |", "|---:|---|---|---|"]
    for row in m25["per_round"]:
        b, a = row["before"], row["after"]
        lines.append(f"| {row['GW']} | {pct(b['coverage_starters'])} → {pct(a['coverage_starters'])} | "
                     f"{pct(b['coverage_all'])} → {pct(a['coverage_all'])} | {b['pinball']:.4f} → {a['pinball']:.4f} |")
    if m25["total"]:
        b, a = m25["total"]["before"], m25["total"]["after"]
        lines += [f"| all | {pct(b['coverage_starters'])} → {pct(a['coverage_starters'])} | {pct(b['coverage_all'])} → "
                  f"{pct(a['coverage_all'])} | {b['pinball']:.4f} → {a['pinball']:.4f} |", "",
                  f"Goal met: **{m25['total']['goal_met']}**. Registered: {m25['registered'] or 'no'}."]
    lines += ["", f"## M24 P(points ≥ {THRESHOLD})", "", f"{m24['players']} player-rounds, {m24['hits']} reached {THRESHOLD}.", "",
              f"Brier on the {m24['brier']['player_rounds']} player-rounds with every source (lower is better):", "",
              "| Source | Brier |", "|---|---:|"] + [f"| {k} | {v:.5f} |" for k, v in m24["brier"].items() if k != "player_rounds"]
    for source, table in m24["calibration"].items():
        lines += ["", f"**Calibration, {source}**", "", "| Bin | Players | Predicted | Observed |", "|---|---:|---:|---:|"]
        lines += [f"| {r['bin']} | {r['players']} | {r['predicted']:.3f} | {r['observed']:.3f} |" for r in table]
    lines += ["", "**Captain on 300 synthetic squads per round** (XI from expected points; Δ against captain by expected points)", "",
              "| Rule | Rounds | Captain points | Δ | 95% CI | MDE |", "|---|---:|---:|---:|---|---:|"]
    for r in m24["captain"]:
        ci = "–" if not r["ci"] else f"{r['ci'][0]:+.2f} … {r['ci'][1]:+.2f}"
        mde = "–" if r["detectable_effect"] is None else f"{r['detectable_effect']:.2f}"
        lines.append(f"| {r['rule']} | {r['rounds']} | {r['mean_captain_points']:.2f} | {r['diff_vs_expected_points']:+.2f} | {ci} | {mde} |")
    lines += ["", f"Captain points raised (CI above zero): {m24['captain_points_raised']}. Registered: {m24['registered'] or 'no'}."]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--no-register", action="store_true")
    args = parser.parse_args(argv)
    print(run(args.root, register=not args.no_register))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
