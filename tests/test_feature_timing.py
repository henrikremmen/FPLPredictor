"""T7: every input column of the production model and the active challengers is classified as
safe before the deadline in data/processed/feature_metadata.csv."""

import json
from pathlib import Path
import sys
import unittest

import joblib
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import build_features

METADATA = ROOT / "data/processed/feature_metadata.csv"


def input_columns(obj, seen=None) -> set[str]:
    """Column names a fitted model reads: sklearn's ``feature_names_in_`` and the repo's ``cols`` lists."""
    seen = set() if seen is None else seen
    if obj is None or id(obj) in seen or isinstance(obj, (str, bytes, int, float, bool, np.ndarray, pd.DataFrame, pd.Series)):
        return set()
    seen.add(id(obj))
    found = set(map(str, getattr(obj, "feature_names_in_", None) if getattr(obj, "feature_names_in_", None) is not None else []))
    if not isinstance(obj, (dict, list, tuple)):
        columns = getattr(obj, "cols", None)
        if isinstance(columns, (list, tuple)) and all(isinstance(c, str) for c in columns):
            found |= set(columns)
    children = obj.values() if isinstance(obj, dict) else obj if isinstance(obj, (list, tuple)) else vars(obj).values() \
        if hasattr(obj, "__dict__") else []
    for child in children:
        found |= input_columns(child, seen)
    return found


def unsafe_inputs(models: dict[str, object], metadata: pd.DataFrame) -> dict[str, list[str]]:
    status = metadata.set_index("feature_name").safe_for_prediction
    return {name: sorted(c for c in input_columns(model) if status.get(c) != "SAFE") for name, model in models.items()
            if any(status.get(c) != "SAFE" for c in input_columns(model))}


def models_in_use(root: Path) -> dict[str, object]:
    from capture_fpl import select_model_path
    paths = {"production": select_model_path(root)}
    for spec_path in (root / "artifacts/challengers").glob("*/challenger.json"):
        spec = json.loads(spec_path.read_text())
        if spec.get("active", True):
            paths[spec["name"]] = spec_path.parent / spec["model_file"]
    return {name: joblib.load(path)["model"] for name, path in paths.items() if path and path.exists()}


class FeatureTimingTest(unittest.TestCase):
    def test_the_check_finds_an_unclassified_or_review_input(self):
        class Fitted:
            def __init__(self, cols):
                self.cols, self.inner = cols, {"step": type("S", (), {"feature_names_in_": np.array(["xP_avg5"])})()}
        metadata = pd.DataFrame({"feature_name": ["minutes_avg5", "xP_avg5"], "safe_for_prediction": ["SAFE", "REVIEW"]})
        self.assertEqual(unsafe_inputs({"m": Fitted(["minutes_avg5", "unknown_column"])}, metadata),
                         {"m": ["unknown_column", "xP_avg5"]})
        self.assertEqual(unsafe_inputs({"m": type("M", (), {"cols": ["minutes_avg5"]})()}, metadata), {})

    @unittest.skipUnless((ROOT / "artifacts/models").exists(), "no local model artifacts")
    def test_every_input_of_production_and_active_challengers_is_safe_before_the_deadline(self):
        models = models_in_use(ROOT)
        self.assertIn("production", models)
        self.assertEqual(unsafe_inputs(models, pd.read_csv(METADATA)), {})

    def test_metadata_file_matches_the_classification_in_build_features(self):
        metadata = pd.read_csv(METADATA, keep_default_na=False)
        raw = metadata[metadata.transformation.isin({"raw/renamed", "raw snapshot", "raw", "copy", "raw pre-match cumulative"})]
        expected = pd.DataFrame([r.__dict__ for r in build_features.raw_feature_metadata(raw.feature_name)])
        pd.testing.assert_frame_equal(raw.reset_index(drop=True), expected, check_dtype=False)
        model_time = pd.DataFrame([r.__dict__ for r in build_features.MODEL_TIME_FEATURES])
        pd.testing.assert_frame_equal(metadata.tail(len(model_time)).reset_index(drop=True), model_time, check_dtype=False)
        inputs = {"position", "was_home", "value", "selected", "transfers_balance"}
        self.assertTrue(metadata.set_index("feature_name").loc[sorted(inputs), "safe_for_prediction"].eq("SAFE").all())


if __name__ == "__main__":
    unittest.main()
