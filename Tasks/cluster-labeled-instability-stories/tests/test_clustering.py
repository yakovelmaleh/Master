import argparse
import copy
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
sys.path.insert(0, str(REPO / "Tasks/diagnose-instability-models/tests"))

import run_clustering as runner
from contracts import read_json, write_json, validate_config, separate_output, digest
from support import LEVELS, PROJECTS, label_column, np, pd, file_hash
from test_milestone2 import make_source

CONFIG = read_json(TASK / "configuration.json")
spec = importlib.util.spec_from_file_location("all_story_submit", TASK / "cluster/submit_jobs.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class FakeEncoder:
    provenance = {"model": "synthetic fixture, not a real encoder", "versions": {"fixture": 1}}

    def __init__(self, cache, config):
        pass

    def encode(self, texts):
        # Deterministic text-only vectors exercise the real downstream path.
        values = [[int(digest(text)[i:i + 4], 16) / 65535 - .5 for i in range(0, 16, 4)]
                  for text in texts]
        return np.asarray(values, dtype=np.float32), [max(1, len(t.split())) for t in texts]

    def close(self):
        pass


class ClusteringTests(unittest.TestCase):
    def test_full_row_fitting_and_label_split_independence(self):
        n = 2200
        rng = np.random.RandomState(5)
        vectors = rng.normal(size=(n, 4)).astype("float32")
        group = pd.DataFrame({
            "row_id": [f"Apache:{i}" for i in range(n)], "issue_key": [str(i) for i in range(n)],
            "project": "Apache", "split": ["train"] * 1000 + ["validation"] * 600 + ["test"] * 600,
            **{label_column(k): rng.randint(0, 2, n) for k in LEVELS},
        })
        config = {**CONFIG, "cluster_iterations": 5}
        with patch.object(runner, "cluster_fit", wraps=runner.cluster_fit) as fit:
            result, centers, contract, representatives = runner.fit_all(group, vectors, config)
        self.assertEqual([len(call.args[0]) for call in fit.call_args_list], [n, n])
        self.assertEqual(contract["fit_rows"], n)
        self.assertEqual(set(result.row_id), set(group.row_id))
        changed = group.copy()
        changed["split"] = "test"
        for k in LEVELS:
            changed[label_column(k)] = 1 - changed[label_column(k)]
        other, centers2, _, reps2 = runner.fit_all(changed, vectors, config)
        np.testing.assert_array_equal(result.cluster, other.cluster)
        np.testing.assert_array_equal(centers, centers2)
        self.assertEqual(representatives, reps2)
        for k in LEVELS:
            np.testing.assert_array_equal(result[label_column(k)], group[label_column(k)])

    def test_incomplete_and_invalid_vectors_rejected(self):
        for values in (np.ones((2, 3)), np.zeros((3, 3)), np.full((3, 3), np.nan)):
            with self.assertRaises(ValueError):
                runner.normalized(values, 3, CONFIG)

    def test_all_project_pipeline_and_resume_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source, reference, population, _, _ = make_source(base)
            args = argparse.Namespace(stage="embed", source_run=source, run_id="all-stories",
                                      output_root=base / "outputs", cache=base / "model-cache",
                                      config=TASK / "configuration.json")
            root = args.output_root / args.run_id
            original = {str(p.relative_to(source)): file_hash(p) for p in source.rglob("*") if p.is_file()}
            real_embed = runner.embed
            def fake_embed(root, inputs, run, config, cache):
                return real_embed(root, inputs, run, config, cache, FakeEncoder)
            with patch.object(runner, "HF", reference), patch.object(runner, "embed", side_effect=fake_embed):
                self.assertEqual(runner.execute(args), 0)
                before = {p: file_hash(p) for p in (root / "embeddings").rglob("*") if p.is_file()}
                # A completed run reuses embeddings without loading any model.
                with patch.object(FakeEncoder, "__init__", side_effect=AssertionError("must reuse")):
                    self.assertEqual(runner.execute(args), 0)
                self.assertTrue(all(file_hash(p) == h for p, h in before.items()))
                args.stage = "cluster"
                args.cache = None
                self.assertEqual(runner.execute(args), 0)
                with self.assertRaisesRegex(ValueError, "already completed"):
                    runner.execute(args)
            assigned = pd.read_csv(root / "assignments.csv")
            self.assertEqual(len(assigned), len(population))
            self.assertFalse(assigned.row_id.duplicated().any())
            self.assertEqual(set(assigned.split), {"train", "validation", "test"})
            profiles = read_json(root / "profiles.json")
            for project in PROJECTS:
                self.assertEqual(profiles["fits"][project]["fit_rows"], 60)
                all_rows = [p for p in profiles["profiles"] if p["project"] == project and p["split"] == "all"]
                self.assertEqual(sum(p["rows"] for p in all_rows), 60)
                for k in LEVELS:
                    self.assertEqual(sum(p["labels"][str(k)]["positive"] for p in all_rows),
                                     int(population[population.project == project][label_column(k)].sum()))
            comparisons = read_json(root / "model_comparisons.json")["comparisons"]
            self.assertEqual({c["split"] for c in comparisons}, {"validation", "test"})
            self.assertTrue(all(not c["adequate_support"] for c in comparisons))
            self.assertIn("Insufficient support", (root / "report.html").read_text())
            state = read_json(root / "cluster_status.json")
            self.assertTrue(all(file_hash(root / p) == h for p, h in state["outputs_sha256"].items()))
            self.assertEqual(original, {str(p.relative_to(source)): file_hash(p)
                                        for p in source.rglob("*") if p.is_file()})
            # Wrong ordering fails even when the source has the same row count.
            run = read_json(root / "run.json")
            project = PROJECTS[0]
            with self.assertRaisesRegex(ValueError, "manifest"):
                runner.embedding_record(root, project, population[population.project == project].iloc[::-1], run, CONFIG)
            vectors = root / "embeddings" / project / "vectors.npy"
            with vectors.open("ab") as stream:
                stream.write(b"changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                runner.embedding_record(root, project, population[population.project == project], run, CONFIG)

    def test_partial_project_resume_and_mixed_encoder_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _, _, population, _, _ = make_source(base)
            root = base / "outputs"
            root.mkdir()
            inputs = {"population": population}
            run = {"identity": "fixture"}
            count = 0
            class Interrupted(FakeEncoder):
                def encode(self, texts):
                    nonlocal count
                    count += 1
                    if count == 2:
                        raise RuntimeError("interruption")
                    return super().encode(texts)
            with self.assertRaisesRegex(RuntimeError, "interruption"):
                runner.embed(root, inputs, run, CONFIG, base, Interrupted)
            manifest = root / "embeddings" / PROJECTS[0] / "manifest.json"
            self.assertTrue(manifest.is_file())
            before = file_hash(manifest)
            class Different(FakeEncoder):
                provenance = {"versions": {"fixture": 2}}
            with self.assertRaisesRegex(ValueError, "environment changed"):
                runner.embed(root, inputs, run, CONFIG, base, Different)
            state = runner.embed(root, inputs, run, CONFIG, base, FakeEncoder)
            self.assertEqual(state["status"], "succeeded")
            self.assertEqual(before, file_hash(manifest))
            self.assertEqual(set(state["projects"]), set(PROJECTS))

    def test_unsafe_output_and_changed_source_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            with self.assertRaises(ValueError):
                separate_output(source, source / "child")
            source.mkdir()
            (source / "a").write_text("one")
            inputs = {"input_sha256": {"a": file_hash(source / "a")}}
            (source / "a").write_text("two")
            with self.assertRaisesRegex(ValueError, "changed"):
                runner.verify_source(source, inputs)

    def test_report_escapes_story_text(self):
        profiles = [{"project": "Apache", "cluster": "C00", "split": "all", "rows": 1,
                     "truncated_rows": 0, "labels": {"5": {"positive": 1, "negative": 0, "prevalence": 1.0}}}]
        reps = [{"project": "Apache", "cluster": "C00", "row_id": "<img>",
                 "split": "test", "labels": {"5": 1}, "model_text": "<script>alert(1)</script>"}]
        fits = {"Apache": {"fit_rows": 1, "effective_clusters": 1,
                           "stability_adjusted_rand": 1, "empty_clusters": 0}}
        report = runner.render_report(profiles, reps, [], fits)
        self.assertNotIn("<script>", report)
        self.assertIn("&lt;script&gt;", report)

    def test_matching_comparison_and_support(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, population, predictions, _ = make_source(Path(tmp))
            assignments = population[["row_id"]].copy()
            assignments["cluster"] = "C00"
            config = {**CONFIG, "minimum_slice_rows": 1,
                      "minimum_slice_positives": 1, "minimum_slice_negatives": 1}
            results = runner.compare_models(population, assignments, predictions, config)
            self.assertEqual(len(results), 6 * 2 * 4 * 3)
            self.assertTrue(all(c["adequate_support"] for c in results))
            self.assertTrue(all(c["auc_prc_difference_model_minus_classical"] > 0 for c in results))
            self.assertTrue(all("average_precision" in c["metrics"]["model"] for c in results))
            broken = predictions.drop(predictions.index[0])
            with self.assertRaisesRegex(ValueError, "population"):
                runner.compare_models(population, assignments, broken, config)


class LauncherTests(unittest.TestCase):
    def test_dispatcher_dry_runs_work_without_scientific_imports(self):
        for stage in ("embed", "cluster"):
            command = ["python3", "-S", str(TASK / "cluster/submit_jobs.py"),
                       "--stage", stage, "--source-run", "/tmp/source",
                       "--run-id", "all-stories", "--partition", "main", "--dry-run"]
            if stage == "embed":
                command += ["--cache", "/tmp/models", "--gres", "gpu:rtx_3090:1"]
            result = subprocess.run(command, check=True, text=True, capture_output=True)
            subprocess.run(["bash", "-n"], input=result.stdout, text=True, check=True)
            self.assertIn("HF_HUB_OFFLINE=1", result.stdout)
            self.assertIn("slurm-%j.err", result.stdout)
            self.assertEqual("#SBATCH --gres" in result.stdout, stage == "embed")
            self.assertIn("04:00:00" if stage == "embed" else "02:00:00", result.stdout)
        result = subprocess.run(["bash", str(REPO / "Tasks/run_cluster_task.sh"),
                                 "cluster-labeled-instability-stories", "--stage", "cluster",
                                 "--source-run", "/tmp/source", "--run-id", "test",
                                 "--partition", "main", "--dry-run"], check=True, capture_output=True, text=True)
        self.assertIn("run_clustering.py", result.stdout)

    def test_invalid_gpu_and_unapproved_encoder_rejected(self):
        config = copy.deepcopy(CONFIG)
        config["encoder"] = "qwen_embedding"
        with self.assertRaises(ValueError):
            validate_config(config)
        for extra in ([], ["--cache", "/tmp/cache", "--gres", "gpu:2"]):
            result = subprocess.run(["python3", "-S", str(TASK / "cluster/submit_jobs.py"),
                                     "--stage", "embed", "--source-run", "/tmp/source",
                                     "--run-id", "test", "--partition", "main", "--dry-run"] + extra,
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
