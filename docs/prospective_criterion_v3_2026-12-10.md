# Pre-registered criterion for a model switch (version 3)

Registered on 10 December 2026 at 17:30 UTC. That is before GW16 is locked (the
window opens 18 December at 05:00 UTC) and before any outcome exists for the
rounds this version covers. [Version 1](prospective_criterion_2026-10-22.md)
and [version 2](prospective_criterion_v2_2026-11-06.md) are unchanged. Both are
still computed and reported for every loop round. The criterion is also in the
code (`CRITERION_V3` in `src/criterion_v3.py`) and is shown on the leaderboard.
Changes require a new, dated version.

## Why a v3

Two things v2 cannot do:

1. **Rounds are lost.** v2 counts only bundles locked inside the 30-hour window.
   GW9, GW11, GW13 and GW14 were never locked, so after seven rounds v2 has one
   counting round. Early bundles (`loop-early-v1`, plan O6) are locked after the
   previous deadline but before the window, on the same rows for all models.
2. **A refit can never pass.** A maintenance refit is the production recipe
   trained on more data. It is not expected to be clearly better, only not
   worse. v2 asks for a clear improvement, so a refit would wait for ever while
   production keeps learning nothing from the current season.

## What counts

- Bundles with protocol `loop-v1` or `loop-early-v1` for **GW16 or later**,
  whose lock started after the registration time. GW15 does not count: its
  forecasts existed before this version was registered.
- **One bundle per round:** the last one locked before the deadline. When a
  round has both an early bundle and a window bundle, the window bundle is
  used. The leaderboard shows the bundle type for every round.
- Only final outcomes: FPL has marked the round `finished` and `data_checked`.
  Lock rules, hashes and identical cohorts are as in v1 and v2.
- The reference is `incumbent`, the production model at the time of the lock.
- Replays of earlier rounds (plan E6) never count. They are diagnostics.

An early bundle uses older information than a window bundle (injury news and
odds can change), but every model in the bundle uses the same information, so
the paired comparison is still fair. Early rounds may be noisier.

## Cohort, primary measure and rule (same as v2)

The cohort is fixed in the lock: the top 100 by the reference's forecast,
players with at least 0.5 probability of an appearance, and every locked squad.
d_r is the cohort mean of (challenger's absolute weekly error − reference's).
A negative value means the challenger is better.

**Primary challenger:** `features_v2_20261106`, eligible for a switch review
only when all three hold:

1. At least **8** counting rounds.
2. The whole 95% interval for the mean of d_r lies **below 0** (block bootstrap
   over rounds, 10,000 draws, seed 20261210).
3. The mean difference in pinball loss (Q10/Q50/Q90) is **≤ 0** when both
   models have quantiles.

**Other challengers** are exploratory: Holm-corrected one-sided p < 0.05, at
least 8 rounds and the pinball guard, as in v2.

## New: rule for a maintenance refit

A challenger named `refit_*` is the production recipe refitted with the current
season's data-checked rounds (`challengers.py refit`, plan M23). It is eligible
for a **manual promotion review** when all three hold:

1. At least **4** counting rounds for that refit.
2. The **upper** end of the 95% interval for the mean of d_r is **below
   +0.010** (same block bootstrap).
3. The mean difference in pinball loss is **below +0.002** when both models
   have quantiles.

This is a non-inferiority test: it shows the refit is at most 0.010 worse in
MAE per cohort player (about 0.5% of an MAE near 2.0), not that it is better.
Each refit is tested on its own rounds. A refit is also reported in the
exploratory table like any other challenger. Passing the rule changes nothing by
itself: promotion is a separate manual command that refuses without a passed
rule and shows the difference first.

## Secondary measures (reported, not deciding)

As in v2: v1 team points, synthetic squads, the shadow season and the E3
measures. From plan E7 and E8 also the decision measure on synthetic squads
and the skill ladder against `fpl_ep_next`.

## Power calculation

Rounds for 80% power (two-sided 95%): n = ((1.96 + 0.84) · σ / δ)²
(`criterion_v2.rounds_needed`). σ is the standard deviation of d_r per round.

**Improvement rule.** v2's estimate σ = 0.032 is kept:

| Real gain δ in MAE per cohort player | Rounds |
|---:|---:|
| 0.05 | 4 (minimum of 8 applies) |
| 0.032 | 8 |
| 0.02 | 20 |

**Refit rule.** δ is the margin minus the refit's true difference
(`criterion_v3.refit_rounds_needed`). The four locked comparisons of a refit
with the reference so far gave d_r = −0.007 and +0.016 (`refit_20261022`, GW8
and GW10) and −0.006 and +0.024 (`refit_20261031`, GW10 and GW12): mean +0.007,
standard deviation 0.015. Four values is very little, so three values of σ are
shown:

| σ of d_r | Rounds if the refit is equally good (true difference 0) | Rounds if it is 0.005 better |
|---:|---:|---:|
| 0.010 | 8 | 4 |
| 0.015 | 18 | 8 |
| 0.020 | 32 | 14 |

With σ near 0.015 a refit that is exactly as good as production needs about 18
counting rounds. If its true difference is near the +0.007 seen so far, the
rule will not pass this season, and that is the intended result. Four rounds is
a floor, not a target: with so few rounds the bootstrap interval is too narrow,
so a pass on four or five rounds should be read with care in the manual review.

## What the criterion does not do

As in v1 and v2, the loop never switches the production model. A switch is a
manual decision. It is documented, dated, with the leaderboard as its basis.
Challengers have `production_eligible: false`.
