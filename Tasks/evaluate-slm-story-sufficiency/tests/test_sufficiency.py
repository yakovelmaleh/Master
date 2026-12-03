import argparse
import copy
from contextlib import nullcontext, redirect_stdout
import hashlib
import importlib.util
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))


def module_at(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = module_at("slm_runner", TASK / "run_experiment.py")
launcher = module_at("slm_launcher", TASK / "cluster/submit_jobs.py")
from common import digest, file_hash, read_json, write_json
from local_backend import LocalBackend, binary_score
from protocol import CELLS, cell_key
import model_adapters
import sufficiency


class FakeBackend:
    calls = []

    def __init__(self, name, cache, config, load_model=False):
        self.name = name
        self.loaded = load_model

    def measure(self, pair):
        if [m["role"] for m in pair] != ["system", "user"]:
            raise AssertionError("Unexpected roles")
        return 800

    def score(self, pair):
        if not self.loaded:
            raise AssertionError("Weights not requested")
        self.calls.append((self.name, copy.deepcopy(pair)))
        return {**binary_score([-1.5, -0.5]), "input_tokens": self.measure(pair)}


def source_fixture(source, contract):
    config = read_json(runner.CONFIG)
    study = {
        "experiment_schema": sufficiency.EXPERIMENT, "prompt": sufficiency.SYSTEM,
        "question": sufficiency.QUESTION, "demonstration_policy": sufficiency.EXAMPLE_POLICY,
        "method": sufficiency.METHOD, "implementation_sha256": sufficiency.implementation_hash(),
        "cells": [list(c) for c in CELLS],
    }
    write_json(source / "study.json", study)
    entries, demonstrations, reference = {}, {}, {"projects": {}}
    for project, level, variant in CELLS:
        key = cell_key(project, level, variant)
        parts = {
            split: [{"row_id": f"{project}:{split}-{i}", "label": i % 2, "input_tokens": 500}
                    for i in range(10 if split == "train" else 4)]
            for split in ("train", "validation", "test")
        }
        selected = sufficiency.select_examples(
            project, level, parts["train"],
            {r["row_id"] for split in ("validation", "test") for r in parts[split]},
            config["seed"],
        )

        def payload(row):
            value = {"project": project, "question": sufficiency.QUESTION,
                     "original_text": f"Original story {row['row_id']}"}
            if variant == "structured":
                value["train_fitted_structured_features"] = {"z_length": 0.25, "a_count": 0.5}
            return value

        examples = []
        for row in selected:
            item = payload(row)
            example = {"original_text": item["original_text"], "prediction": str(row["label"])}
            if variant == "structured":
                example["train_fitted_structured_features"] = item["train_fitted_structured_features"]
            examples.append(example)
        system = sufficiency.system_message(project, examples)
        demonstrations[key] = {"examples": examples, "rows": selected, "system": system}
        transformer = source / "prepared" / project / "transformer.json"
        write_json(transformer, {"synthetic": True})
        partitions = {}
        for split, rows in parts.items():
            path = source / "prepared" / key
            path.mkdir(parents=True, exist_ok=True)
            records = [{"messages": [{"role": "system", "content": system},
                                    {"role": "user", "content": json.dumps(payload(row))}]}
                       for row in rows]
            sufficiency.write_jsonl(path / f"{split}.jsonl", records)
            write_json(path / f"{split}_rows.json", rows)
            partitions[split] = {
                "rows": len(rows), "payload_sha256": file_hash(path / f"{split}.jsonl"),
                "sidecar_sha256": file_hash(path / f"{split}_rows.json"),
            }
            ref = reference["projects"].setdefault(project, {"partitions": {}})["partitions"]
            expected = ref.setdefault(split, {
                "rows": len(rows),
                "row_ids_sha256": hashlib.sha256("\n".join(r["row_id"] for r in rows).encode()).hexdigest(),
                "labels_sha256": {},
            })
            expected["labels_sha256"][str(level)] = hashlib.sha256(
                "\n".join(f"{r['row_id']}\t{r['label']}" for r in rows).encode(),
            ).hexdigest()
        entries[key] = {"project": project, "level": level, "variant": variant,
                        "partitions": partitions, "transformer_sha256": file_hash(transformer)}
    write_json(source / "demonstrations.json", {"entries": demonstrations})
    write_json(source / "prepared.json", {
        "experiment_schema": sufficiency.EXPERIMENT, "entries": entries,
        "demonstrations_sha256": file_hash(source / "demonstrations.json"),
    })
    write_json(contract, reference)


class SourceAndWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "source"
        self.root = self.base / "run"
        self.cache = self.base / "cache"
        self.contract = self.base / "contract.json"
        self.config = read_json(runner.CONFIG)
        source_fixture(self.source, self.contract)
        self.reference_patch = patch.object(runner, "REFERENCE", self.contract)
        self.reference_patch.start()
        self.addCleanup(self.reference_patch.stop)
        self.version_patch = patch.object(runner.importlib.metadata, "version", return_value="fixture")
        self.version_patch.start()
        self.addCleanup(self.version_patch.stop)
        self.implementation_patch = patch.object(runner, "implementation", return_value="fixture-code")
        self.implementation_patch.start()
        self.addCleanup(self.implementation_patch.stop)
        FakeBackend.calls = []

    def prepare(self):
        return runner.prepare(self.root, self.source, self.cache, self.config, FakeBackend)

    def test_sizing_counts_every_oversized_prompt_without_inference_or_limit_changes(self):
        required = self.config["max_input_tokens"] + 1

        class Oversized(FakeBackend):
            def count(self, pair):
                return required

            def measure(self, pair):
                raise AssertionError("Sizing must not enforce or change the limit.")

        before = {str(p): file_hash(p) for p in self.source.rglob("*") if p.is_file()}
        with redirect_stdout(io.StringIO()):
            result = runner.plan(self.root, self.source, self.cache, self.config, Oversized)
        self.assertTrue(result["complete"])
        self.assertEqual(result["input_limit"], self.config["max_input_tokens"])
        self.assertEqual(FakeBackend.calls, [])
        self.assertEqual(set(result["models"]), {"phi", "qwen", "gemma"})
        for summary in result["models"].values():
            self.assertEqual(summary, {"rows": 144, "over_limit_rows": 144, "max_input_tokens": required})
        self.assertEqual(before, {str(p): file_hash(p) for p in self.source.rglob("*") if p.is_file()})
        self.assertEqual(self.config, read_json(runner.CONFIG))
        self.assertEqual({p.name for p in self.root.iterdir()}, {"input-plan.json"})

    def test_failed_sizing_stays_incomplete_and_never_overwrites_evidence(self):
        class Unsupported(FakeBackend):
            def count(self, pair):
                raise ValueError("Unsupported chat template")

        with self.assertRaisesRegex(ValueError, "Unsupported chat"):
            runner.plan(self.root, self.source, self.cache, self.config, Unsupported)
        path = self.root / "input-plan.json"
        result = read_json(path)
        self.assertFalse(result["complete"])
        self.assertEqual(result["active"], {"model": "phi", "cell": "Jira-5-text", "split": "train"})
        before = file_hash(path)
        with self.assertRaisesRegex(ValueError, "Keep existing"):
            runner.plan(self.root, self.source, self.cache, self.config, Unsupported)
        self.assertEqual(file_hash(path), before)
        self.assertFalse((self.root / "prepared.json").exists())

    def study(self):
        return runner.checked_study(self.root, self.config, self.cache)

    def profile_all(self):
        for name in self.config["models"]:
            runner.profile(self.root, name, self.cache, self.config, FakeBackend)

    def test_prepare_preserves_exact_source_and_measures_all_models_without_inference(self):
        before = {str(p): file_hash(p) for p in self.source.rglob("*") if p.is_file()}
        result = self.prepare()
        self.assertEqual(FakeBackend.calls, [])
        self.assertEqual(set(result["lengths"]), {"phi", "qwen", "gemma"})
        self.assertTrue(all(len(cells) == 8 for cells in result["lengths"].values()))
        self.assertEqual(before, {str(p): file_hash(p) for p in self.source.rglob("*") if p.is_file()})
        self.assertEqual(self.prepare(), result)

    def test_structured_json_key_order_is_accepted_without_rewriting_prompts(self):
        examples = read_json(self.source / "demonstrations.json")["entries"]["Jira-5-structured"]
        self.assertNotEqual(
            examples["system"], sufficiency.system_message("Jira", examples["examples"]),
        )
        self.prepare()
        study = self.study()
        backend = FakeBackend("phi", self.cache, self.config, load_model=True)
        runner.score_cell(self.root, study, "phi", ("Jira", 5, "structured"), "validation", backend)
        self.assertEqual(FakeBackend.calls[0][1][0]["content"], examples["system"])

    def test_changed_rubric_or_demonstration_contents_are_rejected(self):
        path = self.source / "demonstrations.json"
        original = read_json(path)
        for change in ("rubric", "content"):
            altered = copy.deepcopy(original)
            entry = altered["entries"]["Jira-5-structured"]
            if change == "rubric":
                entry["system"] = entry["system"].replace("senior software engineer", "junior developer")
            else:
                marker = "\nTRAINING_EXAMPLES_JSON:\n"
                header, _, data = entry["system"].partition(marker)
                examples = json.loads(data)
                examples[0]["original_text"] = "Changed story"
                entry["system"] = header + marker + json.dumps(examples)
            write_json(path, altered)
            manifest = read_json(self.source / "prepared.json")
            manifest["demonstrations_sha256"] = file_hash(path)
            write_json(self.source / "prepared.json", manifest)
            with self.assertRaisesRegex(ValueError, "demonstration prompt differs"):
                self.prepare()

    def test_original_instability_prompt_and_missing_cells_rejected(self):
        study = read_json(self.source / "study.json")
        write_json(self.source / "study.json", {**study, "prompt": "Predict future edits"})
        with self.assertRaisesRegex(ValueError, "matching prepared"):
            self.prepare()
        write_json(self.source / "study.json", study)
        manifest = read_json(self.source / "prepared.json")
        del manifest["entries"]["Jira-5-text"]
        write_json(self.source / "prepared.json", manifest)
        with self.assertRaisesRegex(ValueError, "coverage"):
            self.prepare()

    def test_row_label_and_payload_tampering_rejected(self):
        path = self.source / "prepared/Jira-5-text/validation_rows.json"
        rows = read_json(path)
        rows[0]["label"] ^= 1
        write_json(path, rows)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.prepare()
        manifest = read_json(self.source / "prepared.json")
        manifest["entries"]["Jira-5-text"]["partitions"]["validation"]["sidecar_sha256"] = file_hash(path)
        write_json(self.source / "prepared.json", manifest)
        with self.assertRaisesRegex(ValueError, "historical"):
            self.prepare()

    def test_target_label_metadata_is_never_accepted(self):
        path = self.source / "prepared/Jira-5-text/test.jsonl"
        records = [json.loads(line) for line in path.read_text().splitlines()]
        payload = json.loads(records[0]["messages"][1]["content"])
        payload["label"] = 1
        records[0]["messages"][1]["content"] = json.dumps(payload)
        sufficiency.write_jsonl(path, records)
        manifest = read_json(self.source / "prepared.json")
        manifest["entries"]["Jira-5-text"]["partitions"]["test"]["payload_sha256"] = file_hash(path)
        write_json(self.source / "prepared.json", manifest)
        with self.assertRaisesRegex(ValueError, "metadata"):
            self.prepare()

    def test_oversize_preparation_does_not_finish_or_drop_rows(self):
        class TooLong(FakeBackend):
            def measure(self, pair):
                raise ValueError("input limit")

        with self.assertRaisesRegex(ValueError, "input limit"):
            runner.prepare(self.root, self.source, self.cache, self.config, TooLong)
        self.assertFalse((self.root / "prepared.json").exists())
        self.assertTrue((self.root / "study.json").exists())

    def test_source_environment_and_code_changes_invalidate_resume(self):
        self.prepare()
        with patch.object(runner.importlib.metadata, "version", return_value="different"):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.study()
        with patch.object(runner, "implementation", return_value="different"):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.study()
        with self.assertRaisesRegex(ValueError, "changed"):
            runner.prepare(self.root, self.source, self.base / "other-cache", self.config, FakeBackend)
        path = self.source / "study.json"
        write_json(path, {**read_json(path), "unexpected_change": True})
        with self.assertRaisesRegex(ValueError, "changed"):
            self.study()

    def test_profile_is_synthetic_and_evaluation_requires_it(self):
        self.prepare()
        study = self.study()
        with self.assertRaises(FileNotFoundError):
            runner.evaluate(self.root, study, "phi", self.cache, "validation", FakeBackend)
        runner.profile(self.root, "phi", self.cache, self.config, FakeBackend)
        pair = FakeBackend.calls[0][1]
        self.assertNotIn("Original story", json.dumps(pair))
        self.assertEqual([m["role"] for m in pair], ["system", "user"])
        self.assertEqual(len(json.loads(pair[0]["content"].split("TRAINING_EXAMPLES_JSON:\n")[1])), 10)

    def test_validation_resume_skips_saved_rows_and_rejects_bad_scores(self):
        self.prepare()
        study = self.study()
        runner.profile(self.root, "phi", self.cache, self.config, FakeBackend)
        runner.evaluate(self.root, study, "phi", self.cache, "validation", FakeBackend)
        calls = len(FakeBackend.calls)
        runner.evaluate(self.root, study, "phi", self.cache, "validation", FakeBackend)
        self.assertEqual(len(FakeBackend.calls), calls)
        path = self.root / "scores/phi/Jira-5-text/validation.json"
        saved = read_json(path)
        saved["rows"][0]["score"] = 0.123
        write_json(path, saved)
        with self.assertRaisesRegex(ValueError, "Invalid saved"):
            runner.evaluate(self.root, study, "phi", self.cache, "validation", FakeBackend)

    def test_interrupted_cell_resumes_only_missing_suffix(self):
        self.prepare()
        study = self.study()
        backend = FakeBackend("phi", self.cache, self.config, load_model=True)
        runner.score_cell(self.root, study, "phi", CELLS[0], "validation", backend)
        path = self.root / "scores/phi/Jira-5-text/validation.json"
        saved = read_json(path)
        saved["rows"] = saved["rows"][:2]
        write_json(path, saved)
        FakeBackend.calls = []
        result = runner.score_cell(self.root, study, "phi", CELLS[0], "validation", backend)
        self.assertEqual(len(FakeBackend.calls), 2)
        self.assertEqual(len(result), 4)

    def test_seal_requires_all_cells_and_freezes_validation(self):
        self.prepare()
        study = self.study()
        self.profile_all()
        with self.assertRaises(FileNotFoundError):
            runner.evaluate(self.root, study, "phi", self.cache, "test", FakeBackend)
        for name in self.config["models"]:
            runner.evaluate(self.root, study, name, self.cache, "validation", FakeBackend)
        seal = runner.seal(self.root, study)
        self.assertEqual(len(seal["selections"]), 24)
        with self.assertRaisesRegex(ValueError, "frozen"):
            runner.evaluate(self.root, study, "phi", self.cache, "validation", FakeBackend)
        with self.assertRaisesRegex(ValueError, "after sealing"):
            runner.profile(self.root, "phi", self.cache, self.config, FakeBackend)
        path = self.root / "validation/phi/Jira-5-text.json"
        value = read_json(path)
        write_json(path, {**value, "threshold": 0.42})
        with self.assertRaisesRegex(ValueError, "changed"):
            runner.evaluate(self.root, study, "phi", self.cache, "test", FakeBackend)

    def test_end_to_end_report_uses_all_cells_and_frozen_thresholds(self):
        import numpy as np

        self.prepare()
        study = self.study()
        self.profile_all()
        with self.assertRaises(FileNotFoundError):
            runner.seal(self.root, study)
        for name in self.config["models"]:
            runner.evaluate(self.root, study, name, self.cache, "validation", FakeBackend)
        seal = runner.seal(self.root, study)
        for name in self.config["models"]:
            runner.evaluate(self.root, study, name, self.cache, "test", FakeBackend)
        with patch("data_contract.baseline_predictions", return_value=(np.array([.1, .7, .2, .8]), {})):
            result = runner.report(self.root, study)
        self.assertEqual(result["cells"], 24)
        report = read_json(self.root / "report.json")
        self.assertTrue(report["complete"])
        for entry in report["cells"]:
            key = f"{entry['model']}/{cell_key(entry['project'], entry['level'], entry['variant'])}"
            self.assertEqual(entry["threshold"], seal["selections"][key]["threshold"])
            self.assertIn("auc_prc", entry["test"])
            self.assertIn("average_precision", entry["test"])
            self.assertIn("difference_95", entry["uncertainty"])
        entry = self.root / "test/phi/Jira-5-text.json"
        value = read_json(entry)
        write_json(entry, {**value, "threshold": 0.123})
        with self.assertRaisesRegex(ValueError, "evidence changed"):
            runner.report(self.root, study)


class Tokenizer:
    def apply_chat_template(self, pair, **kwargs):
        self.options = kwargs
        return json.dumps(pair) + "<assistant>"

    def encode(self, text, **kwargs):
        return list(text.encode())


class BackendTests(unittest.TestCase):
    def backend(self, limit=10240):
        backend = LocalBackend.__new__(LocalBackend)
        backend.name = "phi"
        backend.tokenizer = Tokenizer()
        backend.config = {"max_input_tokens": limit}
        return backend

    def test_conditional_binary_score_is_stable_without_clipping(self):
        result = binary_score([-10001, -10000])
        self.assertAlmostEqual(result["score"], 1 / (1 + math.exp(-1)))
        self.assertEqual(result["class_logprobs"], [-10001, -10000])
        self.assertEqual(result["class_probability_mass"], 0)
        self.assertEqual(binary_score([-2, -2])["score"], .5)
        for pair in ([float("nan"), -1], [float("inf"), -1], [0.01, -1], [-1]):
            with self.assertRaises(ValueError):
                binary_score(pair)

    def test_native_template_and_exact_single_token_class_extensions(self):
        backend = self.backend()
        pair = [{"role": "system", "content": "Engineer"}, {"role": "user", "content": "Story"}]
        tokens, classes = backend.inputs(pair)
        self.assertEqual(classes, [ord("0"), ord("1")])
        self.assertEqual(backend.measure(pair), len(tokens))
        self.assertFalse(backend.tokenizer.options["enable_thinking"])
        self.assertTrue(backend.tokenizer.options["add_generation_prompt"])
        with self.assertRaisesRegex(ValueError, "System and User"):
            backend.inputs(pair + [{"role": "assistant", "content": "1"}])
        limited = self.backend(limit=1)
        self.assertEqual(limited.count(pair), len(tokens))
        with self.assertRaisesRegex(ValueError, rf"phi chat prompt requires {len(tokens)} tokens; input limit is 1"):
            limited.inputs(pair)
        original = backend.tokenizer.encode
        backend.tokenizer.encode = lambda text, **kw: (
            original(text) + [999] if text.endswith("1") else original(text)
        )
        with self.assertRaisesRegex(ValueError, "one token"):
            backend.inputs(pair)

    def test_template_rejection_is_not_silently_folded(self):
        backend = self.backend()
        with patch.object(backend.tokenizer, "apply_chat_template", side_effect=ValueError("system unsupported")):
            with self.assertRaisesRegex(ValueError, "system unsupported"):
                backend.inputs([{"role": "system"}, {"role": "user"}])

    def test_scoring_uses_full_vocabulary_logsoftmax_without_generation(self):
        backend = self.backend()
        backend.model = MagicMock()
        probabilities = MagicMock()
        probabilities.__getitem__.side_effect = [Mock(item=lambda: -2.0), Mock(item=lambda: -1.0)]
        logits = backend.model.return_value.logits
        logits.__getitem__.return_value.float.return_value.log_softmax.return_value = probabilities
        torch = SimpleNamespace(
            inference_mode=nullcontext, tensor=Mock(return_value="ids"), long="long",
            ones_like=Mock(return_value="mask"),
        )
        pair = [{"role": "system", "content": "Engineer"}, {"role": "user", "content": "Story"}]
        with patch.dict(sys.modules, {"torch": torch}):
            result = backend.score(pair)
        self.assertAlmostEqual(result["score"], 1 / (1 + math.exp(-1)))
        self.assertEqual(result["class_logprobs"], [-2.0, -1.0])
        backend.model.assert_called_once_with(
            input_ids="ids", attention_mask="mask", use_cache=False, logits_to_keep=1,
        )
        backend.model.generate.assert_not_called()
        logits.__getitem__.return_value.float.return_value.log_softmax.assert_called_once_with(dim=-1)

    def test_pinned_local_generation_loaders_and_cuda_gate(self):
        torch = SimpleNamespace(
            bfloat16="bf16", manual_seed=Mock(),
            cuda=SimpleNamespace(is_available=Mock(return_value=True),
                                 is_bf16_supported=Mock(return_value=True),
                                 current_device=Mock(return_value=0), manual_seed_all=Mock()),
        )
        transformers = SimpleNamespace(
            AutoTokenizer=Mock(), AutoModelForCausalLM=Mock(),
            AutoModelForImageTextToText=Mock(), BitsAndBytesConfig=Mock(),
        )
        config = read_json(runner.CONFIG)
        with patch.dict(sys.modules, {"torch": torch, "transformers": transformers}), patch.object(
            model_adapters, "snapshot_for", return_value=Path("/tmp/pinned-snapshot"),
        ) as snapshot:
            for name in config["models"]:
                backend = LocalBackend(name, "/tmp/cache", config, load_model=True)
                self.assertIsNotNone(backend.model)
                snapshot.assert_called_with("/tmp/cache", name)
            self.assertEqual(transformers.AutoModelForCausalLM.from_pretrained.call_count, 1)
            self.assertEqual(transformers.AutoModelForImageTextToText.from_pretrained.call_count, 2)
            for auto in (transformers.AutoModelForCausalLM, transformers.AutoModelForImageTextToText):
                options = auto.from_pretrained.call_args.kwargs
                self.assertTrue(options["local_files_only"])
                self.assertFalse(options["trust_remote_code"])
                self.assertEqual(options["attn_implementation"], "eager")
                self.assertEqual(options["device_map"], {"": 0})
            torch.cuda.is_available.return_value = False
            with self.assertRaisesRegex(ValueError, "no CPU fallback"):
                LocalBackend("phi", "/tmp/cache", config, load_model=True)


class LauncherTests(unittest.TestCase):
    def args(self, **changes):
        defaults = dict(stage="prepare", model=None, gres=None, cpus=2, source=Path("/tmp/source"),
                        storage=Path("/tmp/slm-storage"), cache=Path("/tmp/hf-cache"), run_id="slm-01",
                        partition="main", time="01:00:00", mem="8G", module="anaconda",
                        conda_env="master-hf", mail_user="notifications@example.invalid")
        return argparse.Namespace(**{**defaults, **changes})

    def test_cpu_and_single_model_gpu_jobs_are_offline_and_do_not_chain(self):
        text = launcher.render(self.args(), Path("/tmp/slm-job"))
        self.assertNotIn("#SBATCH --gres", text)
        self.assertIn("HF_HUB_OFFLINE=1", text)
        self.assertIn("--mail-type=ALL", text)
        self.assertEqual(text.count("run_experiment.py"), 1)
        plan = launcher.render(self.args(stage="plan"), Path("/tmp/plan-job"))
        self.assertNotIn("#SBATCH --gres", plan)
        self.assertIn("run_experiment.py plan", plan)
        gpu = launcher.render(self.args(stage="test", model="phi", gres="gpu:a100:1"), Path("/tmp/job"))
        self.assertIn("#SBATCH --gres=gpu:a100:1", gpu)
        self.assertIn("--model phi", gpu)
        for changes in (dict(stage="validation"), dict(stage="test", model="qwen", gres="gpu:a100:2"),
                        dict(source=None), dict(partition="main\n#SBATCH --exclusive")):
            with self.assertRaises(ValueError):
                launcher.render(self.args(**changes), Path("/tmp/job"))

    def test_master_launcher_discovery_and_dry_run_have_no_side_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            process = subprocess.run(
                ["bash", str(TASK.parent / "run_cluster_task.sh"), TASK.name,
                 "--stage", "prepare", "--source", str(root / "source"),
                 "--storage", str(root / "storage"), "--cache", str(root / "cache"),
                 "--run-id", "dry-run", "--partition", "main", "--dry-run"],
                check=True, capture_output=True, text=True,
            )
            self.assertIn("HF_HUB_OFFLINE=1", process.stdout)
            self.assertEqual(list(root.iterdir()), [])
        self.assertFalse((TASK / "cluster_runs").exists())


if __name__ == "__main__":
    unittest.main()
