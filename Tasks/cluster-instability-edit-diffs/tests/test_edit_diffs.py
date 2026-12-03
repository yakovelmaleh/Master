import argparse
from contextlib import ExitStack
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
sys.path.insert(0, str(REPO / "Tasks/cluster-labeled-instability-stories/tests"))

import diff_contracts as contracts
import edit_diff
import density_clustering
import run_edit_diffs as runner
import evidence
from test_clustering import FakeEncoder
from test_milestone1 import frame
from support import label_column, np, pd, row_hash, sha_bytes
from unstable_model.data import CATEGORICAL_COLUMNS, NUMERIC_COLUMNS, load_dataset, chronological_split


class DiffTests(unittest.TestCase):
    def fields(self, before, after):
        return {name: {"before": before if name == "summary" else "",
                       "after": after if name == "summary" else "",
                       "before_missing": False, "after_missing": False}
                for name in contracts.FIELDS}

    def test_directional_edits_omit_unchanged_text(self):
        result = edit_diff.story_diff(self.fields("Support password login.", "Support passkey login."))
        self.assertEqual(result["model_text"], "FIELD: summary\nREMOVED: password\nADDED: passkey")
        self.assertEqual(result["added_tokens"], 1)
        self.assertEqual(result["removed_tokens"], 1)
        self.assertNotIn("login", result["model_text"])
        opposite = edit_diff.story_diff(self.fields("Support passkey login.", "Support password login."))
        self.assertNotEqual(result["model_text"], opposite["model_text"])

    def test_insert_delete_repetition_case_and_whitespace(self):
        self.assertEqual(edit_diff.field_diff("", "new text")[0]["added"], "new text")
        self.assertEqual(edit_diff.field_diff("old text", "")[0]["removed"], "old text")
        self.assertEqual(edit_diff.field_diff("same\ntext", "same  text"), [])
        self.assertEqual(edit_diff.story_diff(self.fields("", ""))["diff_status"], "no_observable_token_diff")
        self.assertTrue(edit_diff.field_diff("Word.", "word!"))
        repeated = edit_diff.field_diff("x " * 250 + "old", "x " * 250 + "new")
        self.assertEqual([(v["removed"], v["added"]) for v in repeated], [("old", "new")])

    def test_fields_do_not_cancel_and_missing_flags_are_preserved(self):
        fields = self.fields("moved text", "")
        fields["description"] = {"before": "", "after": "moved text",
                                 "before_missing": True, "after_missing": False}
        result = edit_diff.story_diff(fields)
        self.assertIn("FIELD: summary\nREMOVED: moved text", result["model_text"])
        self.assertIn("FIELD: description\nADDED: moved text", result["model_text"])
        self.assertTrue(result["fields"]["description"]["before_missing"])
        with patch.object(edit_diff, "MAX_FIELD_TOKENS", 2):
            with self.assertRaisesRegex(ValueError, "bound"):
                edit_diff.field_diff("one two three", "")


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.reference = self.base / "reference"
        reference = {"projects": {}}
        for project in contracts.PROJECTS:
            raw = frame(60).assign(project=project, created="2019-01-01")
            for column in CATEGORICAL_COLUMNS:
                raw[column] = "fixture"
            for column in NUMERIC_COLUMNS:
                raw[column] = 1
            raw["original_acceptance_criteria_sprint"] = np.nan
            for name in contracts.FIELDS:
                raw[name] = raw[f"original_{name}_sprint"]
            raw["summary"] = [str(value) + f" add requirement {i}"
                              for i, value in enumerate(raw.original_summary_sprint)]
            raw.loc[2, "summary"] = raw.loc[2, "original_summary_sprint"]
            path = self.base / "Data" / project / "features_labels_table_os.csv"
            path.parent.mkdir(parents=True)
            raw.to_csv(path, index=False)
            canonical = load_dataset(self.base / "Data", project, 5)
            canonical["row_id"] = project + ":" + canonical.issue_key.astype(str)
            for k in contracts.LEVELS[1:]:
                canonical[label_column(k)] = raw.set_index("issue_key").loc[canonical.issue_key, label_column(k)].to_numpy()
            parts = chronological_split(canonical, .6, .2)
            reference["projects"][project] = {
                "input_sha256": contracts.file_hash(path),
                "partitions": {name: {
                    "rows": len(part), "row_ids_sha256": row_hash(part.row_id),
                    "labels_sha256": {str(k): sha_bytes("\n".join(
                        f"{r}\t{int(y)}" for r, y in zip(part.row_id, part[label_column(k)])
                    ).encode()) for k in contracts.LEVELS},
                } for name, part in zip(("train", "validation", "test"), parts)},
            }
        contracts.write_json(self.reference / "reference_contract.json", reference)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for module in (contracts, runner, evidence):
            stack.enter_context(patch.object(module, "REPO", self.base))
        for module in (contracts, runner):
            stack.enter_context(patch.object(module, "HF", self.reference))
        stack.enter_context(patch.object(contracts, "code_hash", return_value="fixture-code"))
        self.args = argparse.Namespace(stage="prepare", run_id="diff-test",
                                       output_root=self.base / "outputs", cache=None)
        self.root = self.args.output_root / self.args.run_id

    def prepare_embed(self):
        runner.execute(self.args)
        self.args.stage, self.args.cache = "embed", self.base / "cache"
        embed = runner.embed
        with patch.object(runner, "embed", side_effect=lambda root, run, cache: embed(root, run, cache, FakeEncoder)):
            runner.execute(self.args)

    def test_full_pipeline_fits_each_K_subset_and_retains_empty_diffs(self):
        self.prepare_embed()
        run = contracts.read_json(self.root / "run.json")
        records = runner.load_prepared(self.root, run)
        self.assertEqual(sum(r["diff_status"] != "available" for r in records), 6)
        self.assertEqual({r["fields"]["acceptance_criteria"]["after_missing"] for r in records}, {True})
        state = contracts.read_json(self.root / "embed_status.json")
        self.assertEqual(state["embedded_rows"], len(records) - 6)
        self.args.stage, self.args.cache = "cluster", None
        with patch.object(runner.original, "fit_all", wraps=runner.original.fit_all) as fit:
            self.assertEqual(runner.execute(self.args), 0)
        self.assertEqual(len(fit.call_args_list), 72)
        for call, (project, k, count) in zip(fit.call_args_list, (
                (p, k, c) for p in contracts.PROJECTS for k in contracts.LEVELS for c in contracts.COUNTS)):
            group, values, config = call.args
            expected = [r["row_id"] for r in records if r["project"] == project
                        and r[label_column(k)] == 1 and r["diff_status"] == "available"]
            self.assertEqual(group.row_id.tolist(), expected)
            self.assertEqual(len(values), len(expected))
            self.assertEqual(config["clusters"], count)
            self.assertTrue(group.model_text.str.contains("ADDED:").all())
        assignments = pd.read_csv(self.root / "assignments.csv", keep_default_na=False)
        by_id = {r["row_id"]: r for r in records}
        for _, row in assignments.iterrows():
            self.assertEqual(by_id[row.row_id][label_column(row.K)], 1)
            self.assertEqual(row.split, by_id[row.row_id]["split"])
            for k in contracts.LEVELS:
                self.assertEqual(row[label_column(k)], by_id[row.row_id][label_column(k)])
        empty = assignments[assignments.assignment_status == "no_observable_token_diff"]
        self.assertEqual(len(empty), 6 * 3)
        self.assertTrue(empty.cluster.eq("").all())
        status = contracts.read_json(self.root / "cluster_status.json")
        self.assertEqual(status["successful_cells"], 72)
        self.assertTrue(all(contracts.file_hash(self.root / p) == value
                            for p, value in status["outputs_sha256"].items()))
        self.assertNotIn("torch", sys.modules)
        self.assertNotIn("transformers", sys.modules)
        before = contracts.file_hash(self.root / "assignments.csv")
        self.assertEqual(runner.execute(self.args), 0)
        self.assertEqual(before, contracts.file_hash(self.root / "assignments.csv"))
        self.args.stage = "density"
        self.assertEqual(runner.execute(self.args), 0)
        self.assertEqual(before, contracts.file_hash(self.root / "assignments.csv"))
        density = pd.read_csv(self.root / "density_assignments.csv", keep_default_na=False)
        for _, row in density.iterrows():
            self.assertEqual(by_id[row.row_id][label_column(row.K)], 1)
            self.assertEqual(row.split, by_id[row.row_id]["split"])
            for k in contracts.LEVELS:
                self.assertEqual(row[label_column(k)], by_id[row.row_id][label_column(k)])
        self.assertEqual(runner.execute(self.args), 0)
        with (self.root / "stories.jsonl").open("a") as stream:
            stream.write("\n")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            runner.execute(self.args)

    def test_partial_embedding_resume_and_corruption_detection(self):
        runner.execute(self.args)
        run = contracts.read_json(self.root / "run.json")
        calls = 0

        class Interrupted(FakeEncoder):
            def encode(self, texts):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise RuntimeError("interrupted")
                return super().encode(texts)

        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            runner.embed(self.root, run, self.base / "cache", Interrupted)
        path = self.root / "embeddings/Apache/vectors.npy"
        before = contracts.file_hash(path)
        runner.embed(self.root, run, self.base / "cache", FakeEncoder)
        self.assertEqual(before, contracts.file_hash(path))
        with path.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            runner.embed(self.root, run, self.base / "cache", FakeEncoder)

    def test_single_vector_cells_block_without_fake_clusters(self):
        runner.execute(self.args)
        self.args.stage, self.args.cache = "embed", self.base / "cache"
        embed = runner.embed

        class Identical(FakeEncoder):
            def encode(self, texts):
                return np.ones((len(texts), 4), dtype="float32"), [10] * len(texts)

        with patch.object(runner, "embed", side_effect=lambda root, run, cache: embed(root, run, cache, Identical)):
            runner.execute(self.args)
        for stage, cells, assignments in (("cluster", 72, "assignments.csv"),
                                          ("density", 24, "density_assignments.csv")):
            self.args.stage, self.args.cache = stage, None
            self.assertEqual(runner.execute(self.args), 2)
            self.assertEqual(contracts.read_json(self.root / f"{stage}_status.json")["blocked_cells"], cells)
            assigned = pd.read_csv(self.root / assignments, keep_default_na=False)
            self.assertTrue(assigned.cluster.eq("").all())
            with self.assertRaisesRegex(ValueError, "output exists"):
                runner.execute(self.args)

    def test_changed_data_or_prepared_text_is_rejected(self):
        runner.execute(self.args)
        run = contracts.read_json(self.root / "run.json")
        path = self.root / "stories.jsonl"
        with path.open("a") as stream:
            stream.write("{}\n")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            runner.load_prepared(self.root, run)
        source = self.base / "Data/Apache/features_labels_table_os.csv"
        with source.open("a") as stream:
            stream.write("\n")
        with self.assertRaisesRegex(ValueError, "dataset changed"):
            contracts.verify_inputs(run)

    def test_density_refits_each_K_and_keeps_noise_instead_of_forcing_groups(self):
        self.prepare_embed()
        self.args.stage, self.args.cache = "density", None

        def all_noise(values, settings):
            return np.full(len(values), -1), np.zeros(len(values))

        with patch.object(density_clustering, "fit_density", side_effect=all_noise) as fit:
            self.assertEqual(runner.execute(self.args), 0)
        self.assertEqual(len(fit.call_args_list), 24)
        run = contracts.read_json(self.root / "run.json")
        records = runner.load_prepared(self.root, run)
        for call, (project, k) in zip(fit.call_args_list, (
                (p, k) for p in contracts.PROJECTS for k in contracts.LEVELS)):
            available = runner.available_frame(records, project)
            values, _, _ = runner.original.embedding_record(
                self.root, project, available, run, run["configuration"]["encoder"])
            expected = values[available[label_column(k)].eq(1).to_numpy()]
            np.testing.assert_array_equal(call.args[0], expected)
        cells = contracts.read_json(self.root / "density_clusters.json")["cells"]
        self.assertTrue(all(c["status"] == "succeeded" and c["clusters_found"] == 0 for c in cells))
        self.assertTrue(all(c["noise_rows"] == c["fitted_rows"] for c in cells))
        assigned = pd.read_csv(self.root / "density_assignments.csv", keep_default_na=False)
        self.assertTrue(assigned.cluster.eq("").all())
        self.assertEqual(set(assigned.assignment_status), {"noise", "no_observable_token_diff"})
        self.assertFalse(assigned.duplicated(["row_id", "K"]).any())
        self.assertEqual(len(assigned), sum(sum(r[label_column(k)] for r in records) for k in contracts.LEVELS))
        self.assertFalse((self.root / "assignments.csv").exists())
        state = contracts.read_json(self.root / "density_status.json")
        self.assertEqual(state["status"], "succeeded")
        self.assertTrue(all(contracts.file_hash(self.root / p) == value
                            for p, value in state["outputs_sha256"].items()))
        with (self.root / "embeddings/Apache/vectors.npy").open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            runner.execute(self.args)


class DensityTests(unittest.TestCase):
    def test_group_count_is_discovered_from_different_geometries(self):
        settings = contracts.configuration()["density"]
        for groups in (1, 2, 3):
            rng = np.random.RandomState(17)
            vectors = np.concatenate([
                np.eye(5)[i] + rng.normal(0, .01, size=(30, 5)) for i in range(groups)])
            vectors /= np.linalg.norm(vectors, axis=1)[:, None]
            labels, strengths = density_clustering.fit_density(vectors, settings)
            self.assertEqual(len(set(labels) - {-1}), groups)
            self.assertTrue(np.isfinite(strengths).all())
        with self.assertRaisesRegex(ValueError, "bounds"):
            density_clustering.fit_density(np.eye(5), settings)
        with self.assertRaisesRegex(ValueError, "distinct"):
            density_clustering.fit_density(np.ones((20, 5)), settings)


class LauncherTests(unittest.TestCase):
    def test_explicit_stages_without_scientific_imports(self):
        for stage in ("prepare", "embed", "cluster", "density"):
            arguments = ["--stage", stage, "--run-id", "diffs", "--partition", "cpu", "--dry-run"]
            if stage == "embed":
                arguments += ["--cache", "/tmp/offline-cache", "--gres", "gpu:rtx_3090:1"]
            output = subprocess.check_output(
                ["python3", "-S", str(TASK / "cluster/submit_jobs.py"), *arguments], text=True)
            subprocess.run(["bash", "-n"], input=output, text=True, check=True)
            self.assertEqual("#SBATCH --gres" in output, stage == "embed")
            self.assertIn("--expected-code-sha256", output)
            self.assertIn(f"diffs-{stage}-", output)
            invalid = subprocess.run(
                ["python3", "-S", str(TASK / "cluster/submit_jobs.py"),
                 "--stage", stage, "--run-id", "diffs", "--partition", "cpu", "--dry-run",
                 "--gres", "gpu:2"], capture_output=True, text=True)
            self.assertNotEqual(invalid.returncode, 0)
        output = subprocess.check_output([
            "bash", str(REPO / "Tasks/run_cluster_task.sh"), "cluster-instability-edit-diffs",
            "--stage", "prepare", "--run-id", "diffs", "--partition", "cpu", "--dry-run"], text=True)
        self.assertIn("run_edit_diffs.py", output)

    def test_report_escapes_paired_text(self):
        cell = {"project": "Apache", "K": 5, "requested_clusters": 4, "selected_rows": 1,
                "clustered_rows": 1, "status": "succeeded", "truncated_rows": 0,
                "clusters": [{"cluster": "C00", "rows": 1, "mean_added_tokens": 1, "mean_removed_tokens": 0}],
                "quality": {"populated_clusters": 1, "effective_centers": 1,
                            "alternate_seed_adjusted_rand": 1., "sample_cosine_silhouette": None,
                            "iteration_limit_reached": False}}
        rep = {"project": "Apache", "K": 5, "requested_clusters": 4, "row_id": "<img>",
               "cluster": "C00", "model_text": "<script>", "fields": {}}
        text = runner.render_report([cell], [rep])
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)


if __name__ == "__main__":
    unittest.main()
