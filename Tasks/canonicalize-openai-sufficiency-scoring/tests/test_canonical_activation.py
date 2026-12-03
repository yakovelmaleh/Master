import copy
from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
import canonical_activation as activation
import canonical_runtime as runtime
import canonical_policy as policy
import canonical_scoring as cli
from cloud_control import ControlError, ROOT, RequestBudget
from protocol import digest, file_hash, read_json, write_json
from test_canonical_policy import response

spec = importlib.util.spec_from_file_location(
    "canonical_prior_fixture", TASK.parent / "amend-openai-sufficiency-scoring/tests/test_amendment.py")
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class CanonicalTests(unittest.TestCase):
    def setUp(self):
        self.prior = fixtures.AmendmentTests()
        self.prior.setUp()
        self.addCleanup(self.prior.doCleanups)
        self.prior.activate()
        self.prior.install()
        self.root, self.store, self.client = self.prior.root, self.prior.store, self.prior.client
        data = runtime.evaluation.inputs(self.root, "validate")
        self.batches = policy.previous.batches(data[4], data[0])
        pilot = [b for b in self.batches if b["split"] == "validation"
                 and b["cell"] in {policy.previous.cell_key(*c) for c in policy.previous.PILOT}]
        self.prior.job("validate", "cached-v1", pilot[0])
        self.batch = pilot[1]
        self.bad = response()
        self.bad.model = data[0]["model"]
        good = copy.deepcopy(self.bad)
        good.choices[0].logprobs.content[0].logprob = good.choices[0].logprobs.content[0].top_logprobs[0].logprob
        self.client.chat.completions.create.side_effect = [good, self.bad]
        old = policy.previous_runtime.template(self.root, "amended-validate", "duplicate-failure", self.batch)
        self.prior.approve_job(old["evaluation"])
        old["amendment_approved"] = True
        self.old_path = self.root.parent / "duplicate-failure-approved.json"
        write_json(self.old_path, old)
        self.failed = self.root / "jobs/amended-validate-duplicate-failure"
        self.failed.mkdir()
        (self.failed / "submit.sbatch").write_text("#!/bin/sh\n")
        for name, value in (
            ("submission.json", {
                "schema": "openai-sufficiency-cluster-job-v1", "cloud_access": True,
                "study_sha256": old["evaluation"]["study_sha256"], "stage": old["stage"],
                "status": "submitted", "job_id": "23456", "job_label": "duplicate-failure",
                "amendment_approved": True, "script_sha256": file_hash(self.failed / "submit.sbatch"),
                "amendment_review": {"review_path": str(self.old_path), "review_sha256": file_hash(self.old_path),
                                     "implementation_sha256": policy.previous.implementation_hash()}}),
            ("worker.started", {"job_id": "23456"}),
            ("amendment.started", {"review_sha256": digest(old)}),
        ):
            write_json(self.failed / name, value)
        self.store.budget = RequestBudget(old["storage_request_limit"])
        with self.assertRaisesRegex(ControlError, "Conflicting original"):
            policy.previous_runtime.execute(self.root, old, self.failed)
        write_json(self.failed / "failure.json", {"error_type": "ControlError", "cloud_access_may_have_occurred": True})
        write_json(self.failed / "worker-status.json", {
            "status": "failed", "job_id": "23456", "cloud_access": True, "error_type": "CalledProcessError"})
        self.review = activation.template(self.root, self.old_path)
        self.review.update(remaining_credit_usd="100", expires_at="2100-01-04T00:00:00Z",
                           execution_approved=True, checks={k: True for k in activation.CHECKS})
        self.path = self.root.parent / "canonical-approved.json"
        write_json(self.path, self.review)
        self.directory = self.root / "jobs" / activation.STAGE
        self.directory.mkdir()
        self.client.chat.completions.create.reset_mock()
        self.client.chat.completions.create.side_effect = None
        self.client.chat.completions.create.return_value = self.bad
        self.store.authenticate.reset_mock()

    def activate(self):
        self.store.budget = RequestBudget(100)
        return activation.execute(self.root, self.review, self.directory)

    def install(self):
        (self.directory / "submit.sbatch").write_text("#!/bin/sh\n")
        for name, value in (
            ("worker-status.json", {"status": "succeeded", "stage": activation.STAGE, "job_id": "23457"}),
            ("submission.json", {
                "job_id": "23457", "stage": activation.STAGE, "status": "submitted", "canonical_approved": True,
                "script_sha256": file_hash(self.directory / "submit.sbatch"),
                "canonical_review": {"review_path": str(self.path), "review_sha256": file_hash(self.path),
                                     "implementation_sha256": policy.implementation_hash()}}),
            ("worker.started", {"job_id": "23457"}),
            ("canonical.started", {"review_sha256": digest(self.review)}),
        ):
            write_json(self.directory / name, value)
        return activation.install(self.root, self.path)

    def job(self, stage, label, batch=None, approval=None):
        review = runtime.template(self.root, "canonical-" + stage, label, batch, approval)
        self.prior.approve_job(review["evaluation"])
        review["canonical_policy_approved"] = True
        directory = self.root / "jobs" / f"canonical-{stage}-{label}"
        directory.mkdir()
        self.store.budget = RequestBudget(review["storage_request_limit"])
        result = runtime.execute(self.root, review, directory)
        self.assertLessEqual(result["storage_requests_used"], review["storage_request_limit"])
        return result

    def test_activation_retains_history_and_fences_old_runners(self):
        before = copy.deepcopy(self.store.storage.rows)
        result = self.activate()
        identity = self.review["captured"]
        opkey = runtime.Ledger._key(identity["run"], identity["operation"])
        after = self.store.storage.rows
        for key in before:
            if key not in (ROOT, opkey):
                self.assertEqual(before[key], after[key], key)
        for key in ("total", "pilot_total", "quarantine", "training", "breached", "amendment_sha256"):
            self.assertEqual(before[ROOT][0][key], after[ROOT][0][key])
        self.assertEqual(after[ROOT][0]["io_reserved"], before[ROOT][0]["io_reserved"] + 100)
        self.assertEqual(after[ROOT][0]["sessions"], before[ROOT][0]["sessions"] + 1)
        self.assertEqual(after[opkey][0]["reserved"], before[opkey][0]["reserved"])
        self.assertFalse(after[opkey][0]["actual_complete"])
        self.assertTrue(after[opkey][0]["result"]["provider_request_id_unavailable"])
        self.assertNotIn("request_id", after[opkey][0]["result"])
        self.assertLessEqual(result["storage_requests_used"], 100)
        self.client.chat.completions.create.assert_not_called()
        self.install()
        data = runtime.evaluation.inputs(self.root, "validate")
        for cls in (fixtures.amendment.SufficiencyLedger, fixtures.AmendedLedger):
            old = cls(self.store, data[2], data[3]["storage"], remaining_credit="100")
            old.bind(self.root, data[0])
            old.amendment = result["record"]["previous_amendment"]
            self.store.budget = RequestBudget(100)
            with self.assertRaises(ControlError):
                old._root()
        with self.assertRaises(ControlError):
            self.activate()

    def test_fresh_consent_and_full_capacity_fail_closed(self):
        for mutation in ({"execution_approved": False}, {"checks": {}}, {"expires_at": "2099-01-01T00:00:00Z"},
                         {"storage_request_limit": 101}, {"accepted_result": {}}):
            with self.subTest(mutation=mutation), self.assertRaises(ControlError):
                activation.validate_review(self.root, {**self.review, **mutation})
        self.store.authenticate.assert_not_called()
        before = copy.deepcopy(self.store.storage.rows)
        for low_credit in (False, True):
            self.store.storage.rows = copy.deepcopy(before)
            if low_credit:
                self.review["remaining_credit_usd"] = "21"
            else:
                self.store.storage.rows[ROOT][0]["io_reserved"] = before[ROOT][0]["storage"]["max_requests"] - 100
            with self.subTest(low_credit=low_credit), self.assertRaises(ControlError):
                self.activate()
            self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], before[ROOT][0]["pending"])

    def test_historical_expiry_is_not_fresh_execution_permission(self):
        old = read_json(self.old_path)
        old["evaluation"]["expires_at"] = "2099-01-01T00:00:00Z"
        write_json(self.old_path, old)
        submission = read_json(self.failed / "submission.json")
        submission["amendment_review"]["review_sha256"] = file_hash(self.old_path)
        write_json(self.failed / "submission.json", submission)
        write_json(self.failed / "amendment.started", {"review_sha256": digest(old)})
        with self.assertRaises(ControlError):
            policy.previous_runtime.validate_review(self.root, old)
        fresh = activation.template(self.root, self.old_path)
        self.assertFalse(fresh["execution_approved"])
        with self.assertRaises(ControlError):
            activation.validate_review(self.root, fresh)
        self.store.authenticate.assert_not_called()

    def test_capture_coverage_and_preceding_evidence_are_bound(self):
        paths = list((self.failed / "numeric-responses").glob("*.json"))
        raw_path = paths[0]
        original = read_json(raw_path)
        write_json(raw_path, {**original, "request_sha256": "changed"})
        with self.assertRaises(ControlError):
            activation.template(self.root, self.old_path)
        write_json(raw_path, original)
        summary = next((self.failed / "responses").glob("*.json"))
        write_json(summary, {})
        with self.assertRaises(ControlError):
            activation.template(self.root, self.old_path)
        self.store.authenticate.assert_not_called()

    def test_templates_are_offline_and_stage_consents_are_distinct(self):
        output = self.root.parent / "canonical-template.json"
        with patch.object(sys.modules["openai"], "OpenAI", side_effect=AssertionError("no client")), redirect_stdout(io.StringIO()):
            cli.main(["template", "--root", str(self.root), "--stage", activation.STAGE,
                      "--failed-review", str(self.old_path), "--output", str(output)])
        self.assertFalse(read_json(output)["execution_approved"])
        self.assertEqual(cli.queued_review(self.root, self.path, activation.STAGE, None)["review_sha256"], file_hash(self.path))
        with self.assertRaises(ControlError):
            cli.queued_review(self.root, self.path, activation.STAGE, "not-allowed")
        self.store.authenticate.assert_not_called()
        self.activate()
        self.install()
        output = self.root.parent / "canonical-batch-template.json"
        with patch.object(sys.modules["openai"], "OpenAI", side_effect=AssertionError("no client")), redirect_stdout(io.StringIO()):
            cli.main(["template", "--root", str(self.root), "--stage", "canonical-validate", "--job-label", "next",
                      "--cell", self.batch["cell"], "--start", str(self.batch["start"]), "--output", str(output)])
        review = read_json(output)
        self.prior.approve_job(review["evaluation"])
        with self.assertRaises(ControlError):
            runtime.validate_review(self.root, review)
        review["canonical_policy_approved"] = True
        runtime.validate_review(self.root, review)
        for field in ("rows", "start"):
            altered = copy.deepcopy(review)
            altered["batch"][field] += 1
            with self.assertRaises(ControlError):
                runtime.validate_review(self.root, altered)

    def test_wrong_batch_and_policy_violation_stop_without_resampling(self):
        self.activate()
        self.install()
        wrong = next(b for b in self.batches if b["split"] == "validation" and b != self.batch)
        with self.assertRaises(ControlError):
            self.job("validate", "wrong-next", wrong)
        self.client.chat.completions.create.assert_not_called()
        self.bad.choices[0].logprobs.content[0].logprob += .01
        with self.assertRaises(ControlError):
            self.job("validate", "outside-tolerance", self.batch)
        self.client.chat.completions.create.assert_called_once()
        directory = self.root / "jobs/canonical-validate-outside-tolerance"
        self.assertEqual(len(list((directory / "numeric-responses").glob("*.json"))), 1)
        self.assertEqual(read_json(directory / "canonical-policy-failure.json")["phase"], "canonical_scoring")
        self.assertIsNotNone(self.store.storage.rows[ROOT][0]["pending"])

    def test_missing_predecessor_and_partial_pilot_block_paid_progress(self):
        self.activate()
        self.install()
        run = self.review["captured"]["run"]
        row = self.store.storage.rows.pop("sufficiency-amendment:" + run)
        with self.assertRaisesRegex(ControlError, "predecessor"):
            self.job("validate", "missing-predecessor", self.batch)
        self.client.chat.completions.create.assert_not_called()
        self.store.storage.rows["sufficiency-amendment:" + run] = row
        data = runtime.evaluation.inputs(self.root, "validate")
        path = self.root.parent / "premature-full.json"
        write_json(path, {**data[1], "scope": "full"})
        with self.assertRaises((ControlError, FileNotFoundError)):
            self.job("preflight", "incomplete-pilot", approval=path)
        self.client.chat.completions.create.assert_not_called()
        self.assertEqual(self.store.storage.rows["run:" + run][0]["scope"], "pilot")

    def test_epoch_receipt_attempt_and_pending_changes_block(self):
        original = copy.deepcopy(self.store.storage.rows)
        identity = self.review["captured"]
        receipt = runtime.Ledger._key(identity["run"], identity["operation"] + ":1", "receipt")
        attempt = runtime.Ledger._key(identity["run"], identity["operation"] + ":1", "attempt")
        for change in ("epoch", "pending", "receipt", "attempt", "predecessor"):
            self.store.storage.rows = copy.deepcopy(original)
            if change in ("epoch", "pending"):
                self.store.storage.rows[ROOT][0][change] = "changed"
            elif change == "receipt":
                self.store.storage.rows[receipt] = ({"late": True}, "new")
            elif change == "predecessor":
                self.store.storage.rows["sufficiency-amendment:" + identity["run"]][0]["changed"] = True
            else:
                self.store.storage.rows[attempt][0]["status"] = "changed"
            with self.subTest(change=change), self.assertRaises(ControlError):
                self.activate()
        self.client.chat.completions.create.assert_not_called()

    def test_receipt_race_stale_owner_and_lost_commit_cannot_replay(self):
        original = copy.deepcopy(self.store.storage.rows)
        transaction = self.store.transaction
        identity = self.review["captured"]
        receipt = runtime.Ledger._key(identity["run"], identity["operation"] + ":1", "receipt")
        for mode in ("receipt", "owner", "lost"):
            self.store.storage.rows = copy.deepcopy(original)
            self.directory = self.root / "jobs" / ("race-" + mode)
            self.directory.mkdir()
            def race(changes):
                committing = any(k.startswith("sufficiency-canonical-amendment:") for k, _, _ in changes)
                if committing and mode == "receipt":
                    transaction([(receipt, {"late": True}, None)])
                if committing and mode == "owner":
                    state, etag = self.store.get(ROOT)
                    state["epoch"] = "different"
                    transaction([(ROOT, state, etag)])
                transaction(changes)
                if committing and mode == "lost":
                    raise RuntimeError("lost commit response")
            with self.subTest(mode=mode), patch.object(self.store, "transaction", side_effect=race):
                with self.assertRaises((ControlError, RuntimeError)):
                    self.activate()
            self.assertFalse((self.directory / "result.json").exists())
            with self.assertRaises(ControlError):
                self.activate()
        self.client.chat.completions.create.assert_not_called()

    def test_lost_local_result_blocks_install_and_replay(self):
        exclusive = activation.exclusive_json
        def fail(path, value):
            if path.name == "local-result.json":
                raise OSError("disk failure")
            exclusive(path, value)
        with patch.object(activation, "exclusive_json", side_effect=fail), self.assertRaises(OSError):
            self.activate()
        with self.assertRaises(FileNotFoundError):
            self.install()
        with self.assertRaises(ControlError):
            self.activate()

    def test_partial_install_retains_both_originals_without_cloud_access(self):
        self.activate()
        self.install()
        old = read_json(self.directory / "previous-scoring-amendment.json")
        write_json(self.root / "scoring-amendment.json", old)
        self.store.authenticate.reset_mock()
        self.assertTrue(activation.install(self.root, self.path)["installed"])
        self.store.authenticate.assert_not_called()
        self.assertEqual(read_json(self.directory / "previous-scoring-amendment.json"), old)
        write_json(self.directory / "worker-status.json", {"status": "failed"})
        with self.assertRaises(ControlError):
            activation.install(self.root, self.path)

    def test_raw_write_failure_prevents_scoring(self):
        self.activate()
        self.install()
        exclusive = runtime.exclusive_json
        def fail(path, value):
            if path.parent.name == "numeric-responses":
                raise OSError("disk failure")
            exclusive(path, value)
        with patch.object(runtime, "exclusive_json", side_effect=fail), patch.object(
            policy, "adjust", wraps=policy.adjust
        ) as adjust, self.assertRaises(policy.previous.numeric.CaptureError):
            self.job("validate", "raw-failure", self.batch)
        adjust.assert_not_called()
        self.client.chat.completions.create.assert_called_once()
        self.assertIsNotNone(self.store.storage.rows[ROOT][0]["pending"])

    def test_maximum_retries_fit_actual_per_row_transport_envelope(self):
        self.activate()
        self.install()
        error = self.prior.prior.fixture.fixture.evaluation.openai.APIStatusError("private")
        error.status_code = 429
        error.response = NS(headers={"retry-after": "0"})
        self.client.chat.completions.create.side_effect = [error, error, self.bad] * (self.batch["rows"] - 2)
        costs = []
        begin, finish = runtime.Ledger.begin, runtime.Ledger.finish
        def measured_begin(ledger, *args, **kwargs):
            ledger.test_start = ledger.store.budget.used
            return begin(ledger, *args, **kwargs)
        def measured_finish(ledger, *args, **kwargs):
            value = finish(ledger, *args, **kwargs)
            costs.append(ledger.store.budget.used - ledger.test_start + 4)
            return value
        with patch.object(runtime.Ledger, "begin", measured_begin), patch.object(runtime.Ledger, "finish", measured_finish):
            result = self.job("validate", "three-attempts", self.batch)
        self.assertEqual(result["model_requests"], (self.batch["rows"] - 2) * 3)
        self.assertEqual(len(costs), self.batch["rows"] - 2)
        self.assertLessEqual(max(costs), 3 * 40, costs)

    def test_full_lifecycle_reuses_failed_capture_and_preserves_old_annotations(self):
        self.activate()
        self.install()
        result = self.job("validate", "resume", self.batch)
        self.assertEqual(result["model_requests"], self.batch["rows"] - 2)
        self.assertTrue(result["result"]["cell_complete"])
        data = runtime.evaluation.inputs(self.root, "validate")
        approval = self.root.parent / "canonical-full-approval.json"
        write_json(approval, {**data[1], "scope": "full"})
        self.job("preflight", "full", approval=approval)
        with self.assertRaisesRegex(ValueError, "selection seal"):
            self.job("test", "too-early", next(b for b in self.batches if b["split"] == "test"))
        pilot = {policy.previous.cell_key(*c) for c in policy.previous.PILOT}
        for batch in self.batches:
            if batch["split"] == "validation" and batch["cell"] not in pilot:
                self.job("validate", batch["cell"], batch)
        self.job("seal", "once")
        self.assertEqual(read_json(self.root / "sealed.json")["amendment_sha256"], digest(self.review["manifest"]))
        import test_sufficiency as scientific
        with patch("data_contract.load_project", side_effect=scientific.loader), patch(
            "data_contract.baseline_predictions",
            return_value=(scientific.np.asarray([.1, .9, .1, .9]), {"fixture": True}),
        ):
            for batch in self.batches:
                if batch["split"] == "test":
                    self.job("test", batch["cell"], batch)
        write_json(self.prior.prior.directory / "worker-status.json", {"status": "succeeded"})
        report = self.job("report", "final")["result"]
        self.assertTrue(report["complete"])
        self.assertEqual(len(report["cells"]), 8)
        self.assertIn("pilot_retry_replacements", report)
        self.assertEqual(report["scoring_amendment"]["manifest"]["policy"], policy.POLICY)
        adjustments = read_json(self.root / "numeric-adjustments.json")
        self.assertEqual({row["annotation"]["policy_sha256"] for row in adjustments},
                         {digest(policy.POLICY), digest(policy.previous.POLICY)})


if __name__ == "__main__":
    unittest.main()
