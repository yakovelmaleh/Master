import copy
from datetime import datetime, timedelta, timezone
import importlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from association import bh, contingency, statistics, cluster_intervals
from common import K_COLUMNS, TARGETS, read, sha, source_identity, write
from dataset import completion, chronological_assignment, evidence_components, instant, parent_modules, purged_rows
import modeling
from stacking import forward_scores, generate

REPO = Path(__file__).resolve().parents[2]
parent_modules(REPO)


def fixture(n=120):
    rows = []
    start = datetime(2010, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        day = start + timedelta(days=3 * i)
        row = {
            "row_id": f"Source:P-{i}", "issue_key": f"P-{i}", "source": "Source",
            "created": (day - timedelta(days=1)).isoformat(),
            "time_add_to_sprint": day.isoformat(), "finish_at": (day + timedelta(days=1)).isoformat(),
            "k_observed_at": (day + timedelta(days=2)).isoformat(),
            "smell_observed_at": (day + timedelta(days=2)).isoformat(),
            "partition": "train" if i < .6 * n else "validation" if i < .8 * n else "test",
            "evidence_group": f"g{i}", "purged_shared_evidence": False,
            "original_summary_sprint": "please test acceptance" if i % 2 else "plain story",
            "original_description_sprint": "", "original_acceptance_criteria_sprint": "",
            "issue_type": "Story", "project_key": "P", "priority": "Normal",
            "original_story_points_sprint": i % 5,
            "num_comments_before_sprint": i % 3, "num_changes_text_before_sprint": 1,
            "num_changes_story_point_before_sprint": 0, "time_until_add_to_sprint": 1440,
            "num_issues_cretor_prev": i,
        }
        row.update({k: i % 2 for k in K_COLUMNS})
        row.update({target: i % 2 for target in TARGETS})
        row["model_text"] = row["original_summary_sprint"] + "  "
        rows.append(row)
    return pd.DataFrame(rows)


class ExperimentTests(unittest.TestCase):
    def test_completion_reopened_conflicting_and_missing(self):
        def record(status, history):
            return {"collected_at": "2021-01-10T00:00:00Z",
                    "issue": {"fields": {"status": {"name": status}}},
                    "changelog": [{"created": at, "items": [{"field": "status", "toString": name}]}
                                  for at, name in history]}
        history = [("2021-01-01T00:00:00Z", "Done"), ("2021-01-02T00:00:00Z", "Open"),
                   ("2021-01-03T00:00:00Z", "Closed")]
        self.assertEqual(completion(record("Closed", history)), instant(history[-1][0]))
        absent = record("Closed", history)
        del absent["issue"]["fields"]["status"]
        self.assertEqual(completion(absent), instant(history[-1][0]))
        for value in (record("Open", history[:2]), record("Closed", []), record("Done", history),
                      record("Closed", history + [(history[-1][0], "Open")])):
            with self.assertRaises(ValueError):
                completion(value)

    def test_utc_contract_does_not_guess_raw_timestamps(self):
        with self.assertRaises(ValueError):
            instant("2020-01-01")
        self.assertEqual(instant("2020-01-01", frozen_utc=True), instant("2020-01-01T00:00:00Z"))

    def test_split_ties_and_permutations(self):
        rows = fixture(60).to_dict("records")
        for i in range(35, 40):
            rows[i]["finish_at"] = rows[35]["finish_at"]
        first = chronological_assignment(rows)
        self.assertEqual(first, chronological_assignment(list(reversed(rows))))
        self.assertEqual(len({first[rows[i]["row_id"]] for i in range(35, 40)}), 1)
        partitions = [first[r["row_id"]] for r in rows]
        self.assertEqual(partitions, sorted(partitions, key=["train", "validation", "test"].index))

    def test_shared_evidence_transitive_purge(self):
        rows = [{"row_id": "a", "partition": "train", "evidence_keys": ["pr:1"]},
                {"row_id": "b", "partition": "validation", "evidence_keys": ["pr:1", "commit:2"]},
                {"row_id": "c", "partition": "test", "evidence_keys": ["commit:2"]},
                {"row_id": "d", "partition": "train", "evidence_keys": ["pr:3"]}]
        groups = evidence_components(rows)
        for row in rows:
            row["evidence_group"] = groups[row["row_id"]]
        self.assertEqual(purged_rows(rows), {"a", "b"})

    def test_known_association_and_undefined_cells(self):
        result = statistics([30, 10, 10, 30])
        self.assertAlmostEqual(result["phi"], .5)
        self.assertAlmostEqual(result["risk_difference"], .5)
        self.assertEqual(result["odds_ratio"], 9)
        self.assertIsNone(statistics([10, 0, 0, 0])["phi"])
        self.assertIsNone(statistics([10, 0, 0, 10])["odds_ratio"])
        np.testing.assert_array_equal(contingency([0, 1, 1], [1, 0, 1]), [0, 1, 1, 1])
        self.assertEqual(bh([.01, .04, None, .03]), [.03, .04, None, .04])

    def test_cluster_interval_support(self):
        frame = pd.DataFrame({"evidence_group": ["a"] * 4, "k": [0, 0, 1, 1], "y": [0, 1, 0, 1]})
        self.assertIsNone(cluster_intervals(frame, "k", "y", 20, 7)["phi_ci95"])

    def test_transformer_training_only_and_unseen_category(self):
        frame = fixture(40)
        transform = modeling.Transformer(K_COLUMNS)
        original = transform.fit_transform(frame.iloc[:30])
        means = copy.deepcopy(transform.base.means)
        held = frame.iloc[30:].copy()
        held["project_key"] = "never-seen"
        held["num_comments_before_sprint"] = 100000
        self.assertTrue(np.isfinite(transform.transform(held)).all())
        self.assertEqual(transform.base.means, means)
        np.testing.assert_array_equal(transform.transform(frame.iloc[:30]), original)

    def test_forward_prediction_never_sees_future_or_same_group(self):
        frame = fixture(150)
        frame.loc[90, "evidence_group"] = frame.loc[0, "evidence_group"]
        config = read(Path(__file__).with_name("experiment.json"))
        config["first_stage"]["n_estimators"] = 5
        scores, audit = forward_scores(frame, modeling.Transformer, config)
        self.assertTrue(scores.notna().any().any())
        indexed = frame.set_index("row_id")
        for block in audit:
            self.assertFalse(set(block["predicted_rows"]) & set(block["training_rows"]))
            query = indexed.loc[block["predicted_rows"]]
            training = indexed.loc[block["training_rows"]]
            self.assertFalse(set(query.evidence_group) & set(training.evidence_group))
            self.assertTrue(all(instant(x) < instant(block["prediction_cutoff"]) for x in training.k_observed_at))
        frame["k_observed_at"] = "2030-01-01T00:00:00Z"
        scores, audit = forward_scores(frame, modeling.Transformer, config)
        self.assertTrue(scores.isna().all().all())
        self.assertTrue(all(block["status"] == "unavailable" for block in audit))

    def test_late_validation_outcome_blocks_prospective_selection(self):
        frame = fixture(150)
        frame.loc[frame.partition == "validation", "smell_observed_at"] = "2030-01-01T00:00:00Z"
        config = read(Path(__file__).with_name("experiment.json"))
        config["first_stage"]["n_estimators"] = 5
        with tempfile.TemporaryDirectory() as name:
            output = Path(name)
            write(output / "protocol.json", config)
            result = generate(output, frame, modeling.Transformer)
        self.assertFalse(result["enabled"])
        self.assertEqual(result["counts"]["validation"], 0)

    def test_four_estimators_and_explicit_single_class_metrics(self):
        config = read(Path(__file__).with_name("experiment.json"))
        for name, kind in modeling.FAMILIES.items():
            self.assertIsInstance(modeling.build_model(name, config["models"][name][0], 7), kind)
        result = modeling.metrics([0, 0], [.1, .2], .5)
        self.assertIsNone(result["roc_auc"])
        self.assertIsNone(result["recall"])
        self.assertIsNone(result["precision"])

    def test_sealed_synthetic_round_trip_and_tamper(self):
        config = read(Path(__file__).with_name("experiment.json"))
        config["models"] = {
            "RF": [{"n_estimators": 5, "min_samples_leaf": 2}],
            "XGB": [{"n_estimators": 5, "max_depth": 2}],
            "NN": [{"hidden_layer_sizes": [4], "max_iter": 20}],
            "LR": [{"C": 1.0, "max_iter": 200}],
        }
        config["bootstrap_samples"] = 10
        with tempfile.TemporaryDirectory() as name, patch.object(modeling, "TARGETS", ("introduced::SYN001",)):
            output = Path(name)
            frame = fixture(60)
            frame["k_observed_at"] = "2030-01-01T00:00:00Z"
            frame.to_csv(output / "dataset.csv", index=False)
            write(output / "protocol.json", config)
            write(output / "prepared.json", {"implementation": source_identity(), "parent_repo": str(REPO),
                                             "parent_sources": {}, "artifacts": {
                                                 "dataset.csv": sha(output / "dataset.csv"),
                                                 "protocol.json": sha(output / "protocol.json")}})
            with self.assertRaises(FileNotFoundError):
                modeling.test(output)
            result = modeling.train(output)
            self.assertEqual(result["cells"], 16)
            selections = {p: sha(p) for p in (output / "models").glob("*/selection.json")}
            modeling.train(output)
            self.assertEqual(selections, {p: sha(p) for p in selections})
            modeling.seal(output)
            with self.assertRaises(ValueError):
                modeling.train(output)
            modeling.test(output)
            environment = os.environ.copy()
            environment.pop("PYTHONPATH", None)
            completed = subprocess.run(
                [sys.executable, str(Path(__file__).with_name("run_task.py")),
                 "--stage", "report", "--output", str(output)],
                cwd=name, env=environment, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            report = read(output / "status/report.json")["result"]
            self.assertEqual(report["paired_comparisons"], 8)
            for record in read(output / "model_report.json")["cells"]:
                self.assertEqual(record["row_count"], 12)
            matrix = read(output / "matrix.json")
            for cell in matrix["cells"]:
                selected = read(output / "models" / cell["key"] / "selection.json")
                self.assertEqual(len(selected["validation_predictions"]), 12)
            test_path = output / "test" / (matrix["cells"][0]["key"] + ".json")
            original = test_path.read_bytes()
            test_path.write_bytes(original + b" ")
            with self.assertRaises(ValueError):
                modeling.report(output)
            test_path.write_bytes(original)
            (output / "protocol.json").write_text("{}")
            with self.assertRaises(ValueError):
                modeling.test(output)


if __name__ == "__main__":
    unittest.main()
