import argparse
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
REPO = TASK.parents[1]
sys.path.insert(0, str(TASK))
sys.path.insert(0, str(REPO / "Tasks/cluster-labeled-instability-stories/tests"))
sys.path.insert(0, str(REPO / "Tasks/diagnose-instability-models/tests"))

import run_comparison as runner
from comparison_contracts import COUNTS, read_json, file_hash
from test_clustering import FakeEncoder, CONFIG
from test_milestone2 import make_source
from support import label_column, np, pd


class ComparisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        source, cls.reference, _, _, _ = make_source(cls.base)
        args = argparse.Namespace(stage="embed", source_run=source, run_id="baseline",
                                  output_root=cls.base / "original", cache=cls.base / "cache",
                                  config=runner.original.TASK / "configuration.json")
        real_embed = runner.original.embed

        def fake_embed(root, inputs, run, config, cache):
            return real_embed(root, inputs, run, config, cache, FakeEncoder)

        with patch.object(runner.original, "HF", cls.reference), patch.object(
                runner.original, "embed", side_effect=fake_embed):
            runner.original.execute(args)
            args.stage, args.cache = "cluster", None
            runner.original.execute(args)
        cls.source = args.output_root / args.run_id
        cls.source_hashes = {str(p.relative_to(cls.source)): file_hash(p)
                             for p in cls.source.rglob("*") if p.is_file()}

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def args(self, population, run_id):
        return argparse.Namespace(population=population, source_run=self.source,
                                  run_id=run_id, output_root=self.base / "comparisons")

    def test_complete_all_and_unstable_workflows_without_inference_or_evaluation(self):
        for population in COUNTS:
            with self.subTest(population=population), patch.object(
                    runner.original, "HF", self.reference), patch.object(
                    runner.original.FrozenEncoder, "__init__", side_effect=AssertionError("no inference")), patch.object(
                    runner.original, "compare_models", side_effect=AssertionError("no evaluation")), patch.object(
                    runner.original, "fit_all", wraps=runner.original.fit_all) as fit:
                args = self.args(population, population)
                self.assertEqual(runner.execute(args), 0)
                root = args.output_root / args.run_id
                summary = read_json(root / "comparison.json")
                _, inputs, _, _, _ = runner.source_inputs(self.source)
                expected = inputs["population"]
                if population == "unstable-k5":
                    expected = expected[expected[label_column(5)].eq(1)]
                self.assertEqual(summary["rows"], len(expected))
                self.assertEqual(len(fit.call_args_list), 6 * len(COUNTS[population]))
                self.assertEqual({call.args[2]["clusters"] for call in fit.call_args_list},
                                 set(COUNTS[population]))
                for call in fit.call_args_list:
                    group, vectors, _ = call.args
                    self.assertEqual(len(group), len(vectors))
                    project = group.project.iloc[0]
                    self.assertEqual(group.row_id.tolist(),
                                     expected[expected.project == project].row_id.tolist())
                for count in COUNTS[population]:
                    directory = root / f"clusters-{count:02d}"
                    assigned = pd.read_csv(directory / "assignments.csv")
                    self.assertEqual(set(assigned.row_id), set(expected.row_id))
                    self.assertFalse(assigned.row_id.duplicated().any())
                    aligned = expected.set_index("row_id").loc[assigned.row_id]
                    for column in ["split", *[label_column(k) for k in runner.LEVELS]]:
                        np.testing.assert_array_equal(assigned[column], aligned[column])
                if population == "all":
                    self.assertFalse((root / "clusters-08").exists())
                    baseline = [r for r in summary["comparisons"] if r["clusters"] == 8]
                    self.assertEqual(len(baseline), 6)
                    self.assertTrue(all(r["origin"] == "saved baseline" for r in baseline))
                else:
                    self.assertIn("100% by selection", (root / "report.html").read_text())
                for project in runner.PROJECTS:
                    rows = [r["quality"] for r in summary["comparisons"] if r["project"] == project]
                    self.assertEqual(len({r["silhouette_sample_row_ids_sha256"] for r in rows}), 1)
                    self.assertEqual(len({r["rows"] for r in rows}), 1)
                state = read_json(root / "status.json")
                self.assertEqual(state["status"], "succeeded")
                self.assertTrue(all(file_hash(root / p) == h for p, h in state["outputs_sha256"].items()))
                self.assertNotIn("torch", sys.modules)
                self.assertNotIn("transformers", sys.modules)
                with self.assertRaisesRegex(ValueError, "already exists"):
                    runner.execute(args)
        self.assertEqual(self.source_hashes, {str(p.relative_to(self.source)): file_hash(p)
                                              for p in self.source.rglob("*") if p.is_file()})

    def test_selection_preserves_vector_row_alignment_and_higher_labels_do_not_select(self):
        group = pd.DataFrame({"row_id": ["a", "b", "c"], label_column(5): [1, 0, 1],
                              label_column(10): [0, 0, 1]}, index=[10, 11, 12])
        values = np.array([[1., 0.], [0., 1.], [-1., 0.]])
        coverage = pd.DataFrame({"tokens": [10, 20, 30]})
        selected, vectors, rows = runner.select_rows(group, values, coverage, "unstable-k5")
        self.assertEqual(selected.row_id.tolist(), ["a", "c"])
        np.testing.assert_array_equal(vectors, values[[0, 2]])
        self.assertEqual(rows.tokens.tolist(), [10, 30])
        group[label_column(10)] = 0
        self.assertEqual(runner.select_rows(group, values, coverage, "unstable-k5")[0].row_id.tolist(),
                         ["a", "c"])

    def test_corruption_and_code_drift_fail_before_output(self):
        target = self.source / "embeddings/Apache/vectors.npy"
        original = target.read_bytes()
        try:
            target.write_bytes(original + b"corrupt")
            with patch.object(runner.original, "HF", self.reference):
                with self.assertRaisesRegex(ValueError, "artifact changed"):
                    runner.execute(self.args("all", "corrupt"))
        finally:
            target.write_bytes(original)
        self.assertFalse((self.base / "comparisons/corrupt").exists())
        with patch.object(runner, "source_hash", return_value="changed"):
            with self.assertRaisesRegex(ValueError, "unchanged"):
                runner.source_inputs(self.source)
        args = self.args("all", "queued-code-change")
        args.expected_code_sha256 = "old-code"
        with self.assertRaisesRegex(ValueError, "since submission"):
            runner.execute(args)

    def test_failure_is_recorded_and_source_descendant_is_forbidden(self):
        args = self.args("all", "interrupted")
        with patch.object(runner.original, "HF", self.reference), patch.object(
                runner, "compute", side_effect=ValueError("not enough distinct vectors")):
            with self.assertRaisesRegex(ValueError, "distinct"):
                runner.execute(args)
        self.assertEqual(read_json(args.output_root / args.run_id / "status.json")["status"], "failed")
        args.output_root = self.source
        with self.assertRaisesRegex(ValueError, "separate"):
            runner.execute(args)

    def test_small_group_quality_has_explicit_undefined_silhouette(self):
        group = pd.DataFrame({"row_id": ["one", "two"]})
        assigned = pd.DataFrame({"cluster": ["C00", "C01"]})
        fit = {"effective_clusters": 2, "empty_clusters": 0, "iterations": 2,
               "stability_adjusted_rand": 1.0}
        result = runner.quality(group, np.eye(2), assigned, fit, {**CONFIG, "clusters": 16})
        self.assertIsNone(result["sample_cosine_silhouette"])
        self.assertEqual(result["requested_clusters"], 16)
        self.assertEqual(result["populated_clusters"], 2)
        self.assertIsNotNone(result["silhouette_unavailable_reason"])

    def test_report_escapes_text_and_labels(self):
        variant = {"origin": "new fit", "profiles": [], "representatives": [{
            "project": "Apache", "cluster": "C00", "row_id": "<img>", "split": "test",
            "labels": {"5": 1}, "model_text": "<script>alert(1)</script>",
        }]}
        text = runner.report({4: variant}, {"comparisons": []}, "unstable-k5")
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("not filtered old clusters", text)


class LauncherTests(unittest.TestCase):
    def test_both_task_dispatchers_are_cpu_only_standard_library_and_separate(self):
        for task, population, storage in (
                ("compare-story-cluster-counts", "all", "story-cluster-comparisons"),
                ("cluster-unstable-instability-stories", "unstable-k5", "unstable-story-clusters")):
            args = ["--source-run", "/tmp/baseline", "--run-id", "comparison",
                    "--partition", "cpu", "--dry-run"]
            command = ["python3", "-S", str(REPO / "Tasks" / task / "cluster/submit_jobs.py"), *args]
            result = subprocess.run(command, capture_output=True, text=True, check=True)
            subprocess.run(["bash", "-n"], input=result.stdout, check=True, text=True)
            self.assertIn(f"--population {population}", result.stdout)
            self.assertIn(f"/Tasks/{task}/cluster_runs/", result.stdout)
            self.assertIn(storage, result.stdout)
            self.assertIn('CUDA_VISIBLE_DEVICES=""', result.stdout)
            self.assertNotIn("#SBATCH --gres", result.stdout)
            self.assertNotIn("--cache", result.stdout)
            self.assertIn("--expected-code-sha256", result.stdout)
            dispatch = subprocess.run(["bash", str(REPO / "Tasks/run_cluster_task.sh"), task, *args],
                                      capture_output=True, text=True, check=True)
            self.assertIn("run_comparison.py", dispatch.stdout)
            invalid = subprocess.run(command + ["--gres", "gpu:1"], capture_output=True, text=True)
            self.assertNotEqual(invalid.returncode, 0)

    def test_active_job_blocks_sbatch(self):
        spec = importlib.util.spec_from_file_location("comparison_submit", TASK / "cluster/submit_jobs.py")
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in ("embedding_status.json", "cluster_status.json"):
                runner.write_json(base / "source" / name, {"status": "succeeded"})
            args = argparse.Namespace(population="all", source_run=base / "source",
                                      run_id="busy", output_root=base / "not-submitted",
                                      partition="cpu", module="anaconda", conda_env="master-hf",
                                      mail_user="test@example.org", dry_run=False)
            with patch.object(launcher.subprocess, "check_output", return_value="master-hf-another-job\n") as call:
                with self.assertRaisesRegex(ValueError, "active"):
                    launcher.submit(args)
                self.assertEqual(call.call_count, 1)


if __name__ == "__main__":
    unittest.main()
