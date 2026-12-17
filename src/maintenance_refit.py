"""M23: maintenance refit, its non-inferiority report, and a manual promotion that refuses without v3's rule.

``./update.sh retrain`` calls ``train``: the production recipe refitted with this season's data-checked
rounds (``challengers.train_refit``), registered as ``refit_<date>`` with ``production_eligible`` false,
and a report next to it (``non_inferiority.json``). Evidence:

- **Locked rounds (counts).** Criterion v3's maintenance-refit rule for this challenger: at least four
  rounds, upper 95% bound of Δ MAE below +0.010, Δ pinball below +0.002 against ``incumbent``.
- **Replay (diagnostics).** The same recipe refitted per round (``refit_recipe`` in the newest
  ``artifacts/replay``) against the production artifact used then. Never decides anything.

``promote`` is never called by a script. It prints the difference first, refuses unless the v3 rule
is met for this challenger, and writes a new ``artifacts/models/production_*`` only with ``--yes``.

    python src/maintenance_refit.py train --features data/processed
    python src/maintenance_refit.py report refit_20261210
    python src/maintenance_refit.py promote refit_20261210 [--yes]
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile

import joblib

ROOT = Path(__file__).resolve().parents[1]
CHALLENGERS = "artifacts/challengers"


def report(root: Path, name: str) -> dict:
    """Non-inferiority of ``name`` against ``incumbent``: v3 on locked rounds decides, the replay informs."""
    import prospective_loop
    from criterion_v3 import CRITERION_V3
    from data_quality import EXPLORED_SEASON
    root = Path(root)
    spec = json.loads((root / CHALLENGERS / name / "challenger.json").read_text())
    v3 = prospective_loop.criterion_v3_section(root)
    locked = next((row for row in v3["counted"] if row["model"] == name), None)
    ladder = sorted((root / "artifacts/replay").glob("*/summary.json"))
    replay = None
    if ladder:
        summary = json.loads(ladder[-1].read_text())
        row = next((r for r in summary["sources"]["replay"]["against"]["incumbent"] if r["model"] == "refit_recipe"), None)
        if row:
            replay = {"folder": str(ladder[-1].parent.relative_to(root)), "rounds": row["rounds"],
                      "mae_diff_mean": row["mae_diff_mean"], "mae_diff_ci": row["mae_diff_ci"],
                      "pinball_diff_mean": row["pinball_diff_mean"], "points_diff_mean": row["points_diff_mean"],
                      "points_ci": row["points_ci"]}
    passed = bool(locked and locked.get("refit_rule_met"))
    reason = ("v3 maintenance-refit rule met on locked rounds" if passed else
              "no counted v3 rounds yet" if not locked else
              f"v3 maintenance-refit rule not met ({locked['rounds']} rounds, upper Δ MAE "
              f"{locked['mae_diff_ci'][1] if locked['mae_diff_ci'] else 'n/a'})")
    return {"challenger": name, "generated_at": datetime.now(timezone.utc).isoformat(),
            "registered_at": spec["registered_at"], "current_season_gameweeks": spec.get("current_season_gameweeks"),
            "rule": CRITERION_V3["refit_rule"], "criterion_document": CRITERION_V3["document"],
            "criterion_document_sha256": v3["criterion_document_sha256"],
            "locked_v3": locked, "replay_refit_recipe": replay, "passed": passed, "reason": reason,
            "explored_season_caveat": EXPLORED_SEASON}


def train(root: Path, features_dir: Path, name: str | None = None) -> Path:
    """Refit challenger plus its report. An existing challenger of the same name is reported, not retrained."""
    import challengers
    root = Path(root)
    name = name or f"refit_{datetime.now(timezone.utc):%Y%m%d}"
    folder = root / CHALLENGERS / name
    if not (folder / "challenger.json").exists():
        challengers.train_refit(root, features_dir, name)
    (folder / "non_inferiority.json").write_text(json.dumps(report(root, name), indent=2, default=str))
    return folder


def _production(root: Path) -> dict:
    from capture_fpl import select_model_path
    path = select_model_path(root)
    settings = path.parent / "settings.json" if path else None
    return {"model_path": str(path) if path else None,
            **(json.loads(settings.read_text()) if settings and settings.exists() else {})}


def difference(root: Path, name: str, result: dict) -> list[str]:
    current = _production(root)
    spec = json.loads((Path(root) / CHALLENGERS / name / "challenger.json").read_text())
    locked = result["locked_v3"] or {}
    return [f"Current production: {current.get('model_path')} ({current.get('points_model_family', '?')}, "
            f"{current.get('point_training_rows', '?')} training rows)",
            f"Challenger:         {name} (registered {spec['registered_at']}, {spec.get('training_rows', '?')} training rows, "
            f"this season's rounds {spec.get('current_season_gameweeks')})",
            f"Locked v3 rounds:   {locked.get('rounds', 0)}; Δ MAE {locked.get('mae_diff_mean')}, 95% CI {locked.get('mae_diff_ci')}, "
            f"Δ pinball {locked.get('pinball_diff_mean')}",
            f"Replay (diagnostics): {result['replay_refit_recipe']}",
            f"Rule: {result['reason']}"]


def promote(root: Path, name: str, yes: bool = False) -> Path | None:
    """Manual promotion. Shows the difference, refuses without v3's rule, writes only with ``yes``."""
    root = Path(root)
    result = report(root, name)
    print("\n".join(difference(root, name, result)))
    if not result["passed"]:
        raise SystemExit(f"Refused: {result['reason']}.")
    if not yes:
        print("Rule met. Run again with --yes to make this the production model.")
        return None
    source = root / CHALLENGERS / name / "model.joblib"
    bundle = joblib.load(source)
    destination = Path(tempfile.mkdtemp(prefix=f"production_{name}_", dir=root / "artifacts/models"))
    joblib.dump({**bundle, "production_eligible": True}, destination / "model.joblib")
    (destination / "settings.json").write_text(json.dumps({
        "production_eligible": True, "points_model_family": bundle.get("model_family"), "promoted_from": name,
        "promoted_at": datetime.now(timezone.utc).isoformat(),
        "challenger_sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "non_inferiority": result}, indent=2, default=str))
    print("Production artifact:", destination)
    return destination


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    trainer = sub.add_parser("train")
    trainer.add_argument("--features", type=Path, required=True)
    trainer.add_argument("--name")
    sub.add_parser("report").add_argument("name")
    promoter = sub.add_parser("promote")
    promoter.add_argument("name")
    promoter.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "train":
        print(train(args.root, args.features, args.name))
    elif args.command == "report":
        print(json.dumps(report(args.root, args.name), indent=2, default=str))
    else:
        promote(args.root, args.name, args.yes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
