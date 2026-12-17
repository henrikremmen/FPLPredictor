"""Pre-registered criterion v3 (plan E5; docs/prospective_criterion_v3_2026-12-10.md).

Same cohort, primary measure, block bootstrap and Holm correction as v2
(``criterion_v2``); v1 and v2 are unchanged and still reported. New in v3:

- early bundles (``loop-early-v1``, plan O6) count next to ``loop-v1``, one
  bundle per round: the last one locked before the deadline;
- a non-inferiority rule for a maintenance refit (plan M23): the production
  recipe refitted on more data may be reviewed for promotion when it is shown
  to be not worse, instead of having to be shown better.
"""

from __future__ import annotations

from statistics import NormalDist

import pandas as pd

import criterion_v2

CRITERION_V3 = {
    **{key: criterion_v2.CRITERION_V2[key] for key in (
        "primary_challenger", "reference", "min_rounds", "confidence", "resamples", "cohort", "primary",
        "guard", "multiplicity")},
    "version": 3, "registered": "2026-12-10T17:30:00+00:00",
    "document": "docs/prospective_criterion_v3_2026-12-10.md",
    "first_event": 16, "seed": 20261210, "protocols": ["loop-v1", "loop-early-v1"],
    "applies_to": "loop-v1 and loop-early-v1 bundles from GW16 whose lock started after `registered`; "
                  "one bundle per round, the last before the deadline",
    "refit_rule": {"prefix": "refit_", "min_rounds": 4, "mae_margin": 0.010, "pinball_margin": 0.002,
                   "rule": "upper 95% bound of the mean paired MAE difference below mae_margin and mean pinball "
                           "difference below pinball_margin (when both models have quantiles)"},
}


def select_bundles(entries: list[dict]) -> list[dict]:
    """One bundle per Gameweek: the last one locked before the deadline, whichever protocol.

    Each entry needs ``GW``, ``protocol`` and ``started_at`` (from the lock manifest).
    ``counted`` is added: GW16 or later and locked after registration.
    """
    chosen = {}
    for entry in entries:
        if entry["protocol"] not in CRITERION_V3["protocols"]:
            continue
        started = pd.Timestamp(entry["started_at"])
        if entry["GW"] not in chosen or started > pd.Timestamp(chosen[entry["GW"]]["started_at"]):
            chosen[entry["GW"]] = {**entry, "counted": bool(entry["GW"] >= CRITERION_V3["first_event"]
                                                           and started >= pd.Timestamp(CRITERION_V3["registered"]))}
    return [chosen[gw] for gw in sorted(chosen)]


def summarize(rows: pd.DataFrame) -> list[dict]:
    """v2's statistics with v3's seed, plus the maintenance-refit rule for ``refit_*`` challengers."""
    rule = CRITERION_V3["refit_rule"]
    results = criterion_v2.summarize(rows, CRITERION_V3)
    for row in results:
        row["refit_rule_met"] = None
        if row["model"].startswith(rule["prefix"]):
            upper = row["mae_diff_ci"][1] if row["mae_diff_ci"] else None
            pinball = row["pinball_diff_mean"]
            row["role"] = "maintenance refit"
            row["refit_rule_met"] = bool(row["rounds"] >= rule["min_rounds"] and upper is not None
                                         and upper < rule["mae_margin"]
                                         and (pinball is None or pinball < rule["pinball_margin"]))
    return results


def detectable_effect(sd_per_round: float, rounds: int, power: float = 0.8, confidence: float = 0.95) -> float:
    """Smallest true effect found with the given power after ``rounds`` rounds (inverse of ``rounds_needed``)."""
    z = NormalDist().inv_cdf(1 - (1 - confidence) / 2) + NormalDist().inv_cdf(power)
    return z * sd_per_round / rounds ** 0.5


def refit_rounds_needed(sd_per_round: float, true_difference: float = 0.0) -> int:
    """Rounds for the refit rule to pass with 80% power when the refit's true MAE difference is ``true_difference``."""
    rule = CRITERION_V3["refit_rule"]
    return max(rule["min_rounds"], criterion_v2.rounds_needed(sd_per_round, rule["mae_margin"] - true_difference))
