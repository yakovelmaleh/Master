import copy
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
from pathlib import Path
import sys
import traceback
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
sys.path.insert(0, str(TASK.parent / "canonicalize-openai-sufficiency-scoring/tests"))
import cached_completion as completion
import bound_scoring
import runner_binding
from cloud_control import ControlError, ROOT, RequestBudget
from protocol import digest, file_hash, read_json, write_json
import test_canonical_activation as fixtures


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.prior = fixtures.CanonicalTests()
        self.prior.setUp()
        self.addCleanup(self.prior.doCleanups)
        self.prior.activate()
        self.prior.install()
        self.root, self.store, self.client = self.prior.root, self.prior.store, self.prior.client
        self.control = self.prior.prior.control
        self.batch = self.prior.batch
        old = completion.runtime.template(self.root, "canonical-validate", "import-failure", self.batch)
        self.prior.prior.approve_job(old["evaluation"])
        old["canonical_policy_approved"] = True
        self.old_path = self.root.parent / "import-failure-approved.json"
        write_json(self.old_path, old)
        self.failed = self.root / "jobs/canonical-validate-import-failure"
        self.failed.mkdir()
        (self.failed / "submit.sbatch").write_text("#!/bin/sh\n")
        for name, value in (
            ("submission.json", {
                "schema": "openai-sufficiency-cluster-job-v1", "cloud_access": True,
                "study_sha256": old["evaluation"]["study_sha256"], "stage": old["stage"],
                "status": "submitted", "job_id": "34567", "job_label": "import-failure",
                "canonical_approved": True, "script_sha256": file_hash(self.failed / "submit.sbatch"),
                "canonical_review": {"review_path": str(self.old_path), "review_sha256": file_hash(self.old_path),
                                     "implementation_sha256": completion.policy.implementation_hash()}}),
            ("worker.started", {"job_id": "34567"}),
            ("canonical.started", {"review_sha256": digest(old)}),
        ):
            write_json(self.failed / name, value)
        spec = importlib.util.spec_from_file_location(
            "run_experiment", TASK.parent / "evaluate-openai-story-sufficiency/run_experiment.py")
        wrong = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wrong)
        self.store.budget = RequestBudget(old["storage_request_limit"])
        with patch.dict(sys.modules, {"run_experiment": wrong}):
            try:
                completion.runtime.execute(self.root, old, self.failed)
            except ImportError:
                (self.failed / "slurm-34567.err").write_text(traceback.format_exc())
            else:
                self.fail("Expected the real unqualified-import failure after scoring")
        write_json(self.failed / "failure.json", {"error_type": "ImportError", "cloud_access_may_have_occurred": True})
        write_json(self.failed / "worker-status.json", {
            "status": "failed", "job_id": "34567", "cloud_access": True, "error_type": "CalledProcessError"})
        self.review = completion.template(self.root, self.old_path)
        self.review.update(remaining_credit_usd="100", expires_at="2100-01-04T00:00:00Z",
                           execution_approved=True, checks={k: True for k in completion.CHECKS})
        self.path = self.root.parent / "completion-approved.json"
        write_json(self.path, self.review)
        self.directory = self.root / "jobs" / completion.STAGE
        self.directory.mkdir()
        self.client.chat.completions.create.reset_mock()
        self.store.authenticate.reset_mock()

    def complete(self):
        self.store.budget = RequestBudget(100)
        with patch.object(sys.modules["openai"], "OpenAI", side_effect=AssertionError("No model client")):
            return completion.execute(self.root, self.review, self.directory)

    def install(self):
        (self.directory / "submit.sbatch").write_text("#!/bin/sh\n")
        for name, value in (
            ("worker-status.json", {"status": "succeeded", "stage": completion.STAGE, "job_id": "34568"}),
            ("submission.json", {
                "job_id": "34568", "stage": completion.STAGE, "status": "submitted", "cached_completion_approved": True,
                "script_sha256": file_hash(self.directory / "submit.sbatch"),
                "cached_completion_review": {"review_path": str(self.path), "review_sha256": file_hash(self.path),
                                             "implementation_sha256": completion.implementation_hash()}}),
            ("worker.started", {"job_id": "34568"}),
            ("completion.started", {"review_sha256": digest(self.review)}),
        ):
            write_json(self.directory / name, value)
        return completion.install(self.root, self.path)

    def test_zero_model_completion_preserves_all_prior_rows_and_accounting(self):
        before = copy.deepcopy(self.store.storage.rows)
        result = self.complete()
        after = self.store.storage.rows
        for key in before:
            if key != ROOT:
                self.assertEqual(before[key], after[key], key)
        for key in before[ROOT][0]:
            if key not in ("epoch", "sessions", "io_reserved", "storage"):
                self.assertEqual(before[ROOT][0][key], after[ROOT][0][key], key)
        self.assertEqual(after[ROOT][0]["sessions"], before[ROOT][0]["sessions"] + 1)
        self.assertEqual(after[ROOT][0]["io_reserved"], before[ROOT][0]["io_reserved"] + 100)
        expected = {**before[ROOT][0]["storage"], "max_sessions": before[ROOT][0]["storage"]["max_sessions"] + 1}
        self.assertEqual(after[ROOT][0]["storage"], expected)
        self.assertLessEqual(result["storage_requests_used"], 100)
        self.assertEqual(result["model_calls"], 0)
        self.assertFalse(result["authorizes_continuation"])
        self.client.chat.completions.create.assert_not_called()
        self.assertFalse((self.root / "validation" / self.batch["cell"] / "validation.json").exists())
        self.install()
        self.assertEqual(read_json(self.root / "validation" / self.batch["cell"] / "validation.json"), result["cell_result"])
        self.assertEqual(read_json(self.root / "batches/validation" / self.batch["cell"] / "0.json"),
                         read_json(self.root / "validation" / self.batch["cell"] / "scores.json"))
        with self.assertRaises((ControlError, FileNotFoundError)):
            self.complete()

    def test_metrics_and_threshold_match_the_frozen_cell_completer(self):
        self.complete()
        runner_binding.bind_original()
        from prompt_inference import complete_cell
        emitted = {}
        marker = {"start": 0, "rows": self.batch["rows"], "scores_sha256": self.review["cell_result"]["scores_sha256"]}
        class Capture:
            def artifact(self, run, name):
                return marker
            def record(self, run, name, value):
                value["amendment_sha256"] = completion.digest(completion.runtime.installed(self_root)["manifest"])
                emitted.update(value)
        self_root = self.root
        config = completion.evaluation.frozen_study(self.root)
        records, rows = completion.evaluation.runner.partition(self.root, self.batch["cell"], "validation")
        complete_cell(self.root, config, Capture(), self.batch["cell"], "validation", records, rows,
                      self.review["cell_result"]["model_reference"], None)
        self.assertEqual(emitted, self.review["cell_result"])
        self.client.chat.completions.create.assert_not_called()

    def test_missing_batch_never_rebuilds_or_calls_a_model(self):
        (self.root / "batches/validation" / self.batch["cell"] / "0.json").unlink()
        with self.assertRaises(FileNotFoundError):
            self.complete()
        self.store.authenticate.assert_not_called()
        self.client.chat.completions.create.assert_not_called()

    def test_false_changed_or_expired_review_stops_before_cloud(self):
        for change in ({"execution_approved": False}, {"checks": {}}, {"model_calls": 1},
                       {"expires_at": "2099-01-01T00:00:00Z"}, {"storage_request_limit": 101},
                       {"cell_result": {}}, {"future_schedule": {}}):
            with self.subTest(change=change), self.assertRaises(ControlError):
                completion.validate_review(self.root, {**self.review, **change})
        self.store.authenticate.assert_not_called()

    def test_expired_historical_review_is_evidence_only(self):
        old = read_json(self.old_path)
        old["evaluation"]["expires_at"] = "2099-01-01T00:00:00Z"
        write_json(self.old_path, old)
        submission = read_json(self.failed / "submission.json")
        submission["canonical_review"]["review_sha256"] = file_hash(self.old_path)
        write_json(self.failed / "submission.json", submission)
        write_json(self.failed / "canonical.started", {"review_sha256": digest(old)})
        with self.assertRaises(ControlError):
            completion.runtime.validate_review(self.root, old)
        fresh = completion.template(self.root, self.old_path)
        self.assertFalse(fresh["execution_approved"])
        with self.assertRaises(ControlError):
            completion.validate_review(self.root, fresh)
        self.store.authenticate.assert_not_called()

    def test_changed_capture_or_batch_is_rejected_offline(self):
        path = next((self.failed / "adjustments").glob("*.json"))
        original = read_json(path)
        write_json(path, {**original, "score": .12345})
        with self.assertRaises(ControlError):
            self.complete()
        write_json(path, original)
        batchpath = self.root / "batches/validation" / self.batch["cell"] / "0.json"
        scores = read_json(batchpath)
        scores[0]["label"] = 1 - scores[0]["label"]
        write_json(batchpath, scores)
        with self.assertRaises(ControlError):
            self.complete()
        self.store.authenticate.assert_not_called()

    def test_epoch_pending_batch_grant_seal_and_existing_completion_block(self):
        original = copy.deepcopy(self.store.storage.rows)
        run = self.prior.review["captured"]["run"]
        keys = {
            "batch": completion.CompletionLedger._key(run, "batch-validation-" + self.batch["cell"] + "-0", "artifact"),
            "cell": completion.CompletionLedger._key(run, "validation-" + self.batch["cell"], "artifact"),
            "seal": completion.CompletionLedger._key(run, "seal", "artifact"),
            "grant": completion.CompletionLedger._key(run, "validate:import-failure", "sufficiency-evaluation-job"),
        }
        for change in ("epoch", "pending", *keys):
            self.store.storage.rows = copy.deepcopy(original)
            if change in ("epoch", "pending"):
                self.store.storage.rows[ROOT][0][change] = "changed"
            else:
                self.store.storage.rows[keys[change]] = ({"changed": True}, "changed")
            with self.subTest(change=change), self.assertRaises(ControlError):
                self.complete()
        self.client.chat.completions.create.assert_not_called()

    def test_full_capacity_and_credit_are_checked_without_refunds(self):
        original = copy.deepcopy(self.store.storage.rows)
        for mode in ("requests", "sessions", "credit"):
            self.store.storage.rows = copy.deepcopy(original)
            state = self.store.storage.rows[ROOT][0]
            if mode == "requests":
                state["io_reserved"] = state["storage"]["max_requests"] - 100
            elif mode == "sessions":
                state["sessions"] = state["storage"]["max_sessions"] - 1
            else:
                self.review["remaining_credit_usd"] = "21"
            with self.subTest(mode=mode), self.assertRaises(ControlError):
                self.complete()
            self.assertEqual(self.store.storage.rows[ROOT][0]["total"], original[ROOT][0]["total"])
        self.client.chat.completions.create.assert_not_called()

    def test_late_cell_race_stale_owner_and_lost_commit_are_not_replayed(self):
        original = copy.deepcopy(self.store.storage.rows)
        transaction = self.store.transaction
        run = self.prior.review["captured"]["run"]
        cellkey = completion.CompletionLedger._key(run, "validation-" + self.batch["cell"], "artifact")
        for mode in ("cell", "owner", "lost"):
            self.store.storage.rows = copy.deepcopy(original)
            self.directory = self.root / "jobs" / ("completion-race-" + mode)
            self.directory.mkdir()
            def race(changes):
                committing = any(k.startswith("sufficiency-cached-completion:") for k, _, _ in changes)
                if committing and mode == "cell":
                    transaction([(cellkey, {"value": {"different": True}}, None)])
                if committing and mode == "owner":
                    state, etag = self.store.get(ROOT)
                    state["epoch"] = "different"
                    transaction([(ROOT, state, etag)])
                transaction(changes)
                if committing and mode == "lost":
                    raise RuntimeError("lost commit response")
            with self.subTest(mode=mode), patch.object(self.store, "transaction", side_effect=race):
                with self.assertRaises((ControlError, RuntimeError)):
                    self.complete()
            self.assertFalse((self.directory / "result.json").exists())
            with self.assertRaises(ControlError):
                self.complete()

    def test_lost_local_confirmation_blocks_install_and_replay(self):
        exclusive = completion.exclusive_json
        def fail(path, value):
            if path.name == "local-result.json":
                raise OSError("disk failure")
            exclusive(path, value)
        with patch.object(completion, "exclusive_json", side_effect=fail), self.assertRaises(OSError):
            self.complete()
        with self.assertRaises(FileNotFoundError):
            self.install()
        with self.assertRaises(ControlError):
            self.complete()

    def test_partial_local_installation_uses_same_receipt_and_keeps_old_storage(self):
        self.complete()
        self.install()
        old = read_json(self.directory / "previous-cloud-approval.json")
        write_json(self.control / "cloud-approval.json", old)
        (self.root / "validation" / self.batch["cell"] / "validation.json").unlink()
        self.store.authenticate.reset_mock()
        self.assertTrue(completion.install(self.root, self.path)["installed"])
        self.store.authenticate.assert_not_called()
        self.assertEqual(read_json(self.directory / "previous-cloud-approval.json"), old)
        write_json(self.directory / "worker-status.json", {"status": "failed"})
        with self.assertRaises(ControlError):
            completion.install(self.root, self.path)

    def test_completion_cli_requires_own_consent_and_cannot_reenter(self):
        args = ["execute", "--root", str(self.root), "--review", str(self.path)]
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            completion.main(args)
        self.store.authenticate.assert_not_called()
        self.store.budget = RequestBudget(100)
        with redirect_stdout(io.StringIO()):
            completion.main([*args, "--execute-approved-completion"])
        self.store.authenticate.reset_mock()
        with self.assertRaises(FileExistsError):
            completion.main([*args, "--execute-approved-completion"])
        self.store.authenticate.assert_not_called()
        self.client.chat.completions.create.assert_not_called()

    def test_existing_candidate_is_not_overwritten_or_committed(self):
        path = self.directory / "cell-scores.json"
        path.write_text("preserved")
        with self.assertRaises(FileExistsError):
            self.complete()
        self.assertEqual(path.read_text(), "preserved")
        self.assertFalse((self.directory / "local-result.json").exists())
        key = "sufficiency-cached-completion:" + self.prior.review["captured"]["run"]
        self.assertNotIn(key, self.store.storage.rows)

    def test_installer_rejects_changed_receipt_candidates_evidence_and_marker(self):
        self.complete()
        self.install()
        paths = (self.directory / "new-cloud-approval.json", self.directory / "cell-validation.json",
                 self.failed / "canonical.started", self.directory / "installation.json")
        for path in paths:
            original = path.read_bytes()
            write_json(path, {"changed": True})
            with self.subTest(path=path.name), self.assertRaises(ControlError):
                completion.install(self.root, self.path)
            path.write_bytes(original)

    def test_bound_next_stages_accept_completion_without_repeating_the_cell(self):
        self.complete()
        self.install()
        data = completion.evaluation.inputs(self.root, "validate")
        approval = self.root.parent / "bound-full-approval.json"
        write_json(approval, {**data[1], "scope": "full"})
        pilot = {completion.previous.cell_key(*c) for c in completion.previous.PILOT}
        batch = next(b for b in self.prior.batches if b["split"] == "validation" and b["cell"] not in pilot)
        for stage, selected, new_approval in (("canonical-preflight", None, approval), ("canonical-validate", batch, None)):
            review = completion.runtime.template(self.root, stage, "bound-next", selected, new_approval)
            self.prior.prior.approve_job(review["evaluation"])
            review["canonical_policy_approved"] = True
            path = self.root.parent / (stage + "-bound.json")
            write_json(path, review)
            self.store.budget = RequestBudget(review["storage_request_limit"])
            args = ["execute", "--root", str(self.root), "--review", str(path),
                    "--execute-approved-canonical", "--runner-binding-sha256", runner_binding.implementation_hash()]
            with patch.dict(sys.modules), redirect_stdout(io.StringIO()):
                sys.modules.pop("run_experiment", None)
                bound_scoring.main(args)
                with self.assertRaises(FileExistsError):
                    bound_scoring.main(args)
            directory = self.root / "jobs" / (stage + "-bound-next")
            result = read_json(directory / "result.json")
            self.assertEqual(result["model_requests"], selected["rows"] if selected else 0)
            self.assertEqual(read_json(directory / "runner-binding.started")["runner_binding_sha256"],
                             runner_binding.implementation_hash())
        self.assertEqual(self.client.chat.completions.create.call_count, batch["rows"])


if __name__ == "__main__":
    unittest.main()
