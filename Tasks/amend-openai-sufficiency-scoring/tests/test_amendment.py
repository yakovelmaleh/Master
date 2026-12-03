import copy
import importlib.util
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
import amendment
import amendment_policy as policy
import amended_runtime as runtime
from amended_ledger import AmendedLedger
from cloud_control import ControlError, ROOT, RequestBudget
from protocol import digest, file_hash, read_json, write_json

spec = importlib.util.spec_from_file_location(
    "amendment_prior_fixture", TASK.parent / "resolve-openai-sufficiency-pilot-retry/tests/test_pilot_resolution.py")
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class AmendmentTests(unittest.TestCase):
    def setUp(self):
        self.prior = fixtures.PilotResolutionTests()
        self.prior.setUp()
        self.addCleanup(self.prior.doCleanups)
        self.root, self.store = self.prior.root, self.prior.store
        self.prior.execute()
        self.client = self.prior.fixture.fixture.client
        self.control = self.prior.fixture.control
        for patcher in (
            patch.object(amendment.legacy, "InspectionStore", return_value=self.store),
            patch("cloud_control.CONTROL", self.control),
            patch.object(policy.evaluation, "access_at",
                         side_effect=lambda binding: read_json(self.control / "cloud-approval.json")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        config = policy.evaluation.frozen_study(self.root)
        response = policy.numeric.synthetic_response("tiny-positive")
        response.model = config["model"]
        self.client.chat.completions.create.side_effect = None
        self.client.chat.completions.create.return_value = response
        old = policy.numeric_runner.template(self.root, "positive-failure")
        old["numeric_capture_approved"] = True
        self.approve_job(old["evaluation"])
        self.old_path = self.root.parent / "positive-failure-approved.json"
        write_json(self.old_path, old)
        directory = self.root / "jobs/numeric-validate-positive-failure"
        directory.mkdir()
        (directory / "submit.sbatch").write_text("#!/bin/sh\n")
        write_json(directory / "submission.json", {
            "schema": "openai-sufficiency-cluster-job-v1", "cloud_access": True,
            "study_sha256": old["evaluation"]["study_sha256"],
            "stage": "numeric-validate", "status": "submitted", "job_id": "12345",
            "job_label": "positive-failure", "pilot_diagnostics_approved": True,
            "script_sha256": file_hash(directory / "submit.sbatch"),
            "pilot_diagnostics_review": amendment.legacy.queued_review(
                self.root, self.old_path, "numeric-validate", "positive-failure"),
        })
        write_json(directory / "worker.started", {"job_id": "12345"})
        write_json(directory / "pilot-diagnostics.started", {"review_sha256": digest(old)})
        self.store.budget = RequestBudget(old["evaluation"]["storage_request_limit"])
        with self.assertRaisesRegex(ValueError, "Invalid class"):
            policy.numeric_runner.execute(self.root, old, directory)
        write_json(directory / "failure.json", {"error_type": "ValueError", "cloud_access_may_have_occurred": True})
        write_json(directory / "worker-status.json", {
            "status": "failed", "job_id": "12345", "cloud_access": True, "error_type": "CalledProcessError",
        })
        self.review = amendment.template(self.root, self.old_path)
        self.review.update(remaining_credit_usd="100", expires_at="2100-01-04T00:00:00Z",
                           execution_approved=True, checks={k: True for k in amendment.CHECKS})
        self.path = self.root.parent / "amendment-approved.json"
        write_json(self.path, self.review)
        self.directory = self.root / "jobs" / amendment.STAGE
        self.directory.mkdir()
        self.client.chat.completions.create.reset_mock()
        self.store.authenticate.reset_mock()

    @staticmethod
    def approve_job(job):
        job.update(remaining_credit_usd="100", expires_at="2100-01-04T00:00:00Z",
                   execution_approved=True, checks={k: True for k in policy.evaluation.CHECKS})

    def activate(self):
        self.store.budget = RequestBudget(100)
        return amendment.execute(self.root, self.review, self.directory)

    def job(self, stage, label, batch=None, approval=None):
        review = runtime.template(self.root, "amended-" + stage, label, batch, approval)
        self.approve_job(review["evaluation"])
        review["amendment_approved"] = True
        directory = self.root / "jobs" / f"amended-{stage}-{label}"
        directory.mkdir()
        self.store.budget = RequestBudget(review["storage_request_limit"])
        result = runtime.execute(self.root, review, directory)
        self.assertLessEqual(result["storage_requests_used"], review["storage_request_limit"])
        return result

    def install(self):
        (self.directory / "submit.sbatch").write_text("#!/bin/sh\n")
        for name, value in (
            ("worker-status.json", {"status": "succeeded", "stage": amendment.STAGE, "job_id": "12346"}),
            ("submission.json", {
                "job_id": "12346", "stage": amendment.STAGE, "status": "submitted", "amendment_approved": True,
                "script_sha256": file_hash(self.directory / "submit.sbatch"),
                "amendment_review": {"review_path": str(self.path), "review_sha256": file_hash(self.path),
                                     "implementation_sha256": policy.implementation_hash()},
            }),
            ("worker.started", {"job_id": "12346"}),
            ("amendment.started", {"review_sha256": digest(self.review)}),
        ):
            write_json(self.directory / name, value)
        amendment.install(self.root, self.path)

    def test_activation_preserves_all_reservations_attempt_and_quarantine(self):
        before = copy.deepcopy(self.store.storage.rows)
        result = self.activate()
        captured = self.review["captured"]
        opkey = amendment.SufficiencyLedger._key(captured["run"], captured["operation"])
        after = self.store.storage.rows
        for key in before:
            if key not in (ROOT, opkey):
                self.assertEqual(before[key], after[key], key)
        for key in ("total", "pilot_total", "quarantine", "training", "breached"):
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
        data = policy.evaluation.inputs(self.root, "validate")
        old = amendment.SufficiencyLedger(self.store, data[2], data[3]["storage"], remaining_credit="100")
        old.bind(self.root, data[0])
        self.store.budget = RequestBudget(100)
        with self.assertRaises(ControlError):
            old._root()
        with self.assertRaises(ControlError):
            self.activate()

    def test_false_or_changed_review_stops_before_cloud_access(self):
        for mutation in (
            {"execution_approved": False}, {"checks": {}}, {"expires_at": "2099-01-01T00:00:00Z"},
            {"storage_request_limit": 101}, {"reported_usage_cost_usd": "0"},
            {"manifest": {**self.review["manifest"], "policy": {"epsilon": "0.1"}}},
        ):
            with self.subTest(mutation=mutation), self.assertRaises(ControlError):
                amendment.validate_review(self.root, {**self.review, **mutation})
        self.store.authenticate.assert_not_called()

    def test_changed_epoch_pending_receipt_and_attempt_block_acceptance(self):
        original = copy.deepcopy(self.store.storage.rows)
        identity = self.review["captured"]
        receipt = amendment.SufficiencyLedger._key(identity["run"], identity["operation"] + ":1", "receipt")
        attempt = amendment.SufficiencyLedger._key(identity["run"], identity["operation"] + ":1", "attempt")
        for change in ("epoch", "pending", "receipt", "attempt"):
            self.store.storage.rows = copy.deepcopy(original)
            if change in ("epoch", "pending"):
                self.store.storage.rows[ROOT][0][change] = "changed"
            elif change == "receipt":
                self.store.storage.rows[receipt] = ({"request_sha256": identity["request_sha256"]}, "changed")
            else:
                self.store.storage.rows[attempt][0]["status"] = "changed"
            with self.subTest(change=change), self.assertRaises(ControlError):
                self.activate()
        self.client.chat.completions.create.assert_not_called()

    def test_resumed_exact_batch_reuses_saved_response_without_a_new_sample(self):
        self.activate()
        self.install()
        data = policy.evaluation.inputs(self.root, "validate")
        batch = next(b for b in policy.batches(data[4], data[0]) if
                     b["split"] == "validation" and b["cell"] == policy.cell_key(*policy.PILOT[0]))
        review = runtime.template(self.root, "amended-validate", "resume", batch)
        self.approve_job(review["evaluation"])
        review["amendment_approved"] = True
        directory = self.root / "jobs/amended-validate-resume"
        directory.mkdir()
        self.store.budget = RequestBudget(review["storage_request_limit"])
        result = runtime.execute(self.root, review, directory)
        self.assertTrue(result["result"]["cell_complete"])
        self.assertLessEqual(result["storage_requests_used"], review["storage_request_limit"])
        scores = read_json(self.root / "validation" / batch["cell"] / "scores.json")
        self.assertEqual(len(scores), batch["rows"])
        self.assertEqual(sum("numeric_amendment" in row for row in scores), 1)
        self.assertEqual(result["model_requests"], 0)
        self.client.chat.completions.create.assert_not_called()

    def test_full_preflight_seal_test_and_report_share_one_policy(self):
        self.activate()
        self.install()
        data = policy.evaluation.inputs(self.root, "validate")
        batches = policy.batches(data[4], data[0])
        pilot = {policy.cell_key(*cell) for cell in policy.PILOT}
        for b in batches:
            if b["split"] == "validation" and b["cell"] in pilot:
                self.job("validate", b["cell"], b)
        approval = self.root.parent / "amended-full-approval.json"
        write_json(approval, {**data[1], "scope": "full"})
        self.assertEqual(self.job("preflight", "full", approval=approval)["result"]["authorized_scope"], "full")
        count = self.client.chat.completions.create.call_count
        with self.assertRaisesRegex(ValueError, "selection seal"):
            self.job("test", "too-early", next(b for b in batches if b["split"] == "test"))
        self.assertEqual(self.client.chat.completions.create.call_count, count)
        for b in batches:
            if b["split"] == "validation" and b["cell"] not in pilot:
                self.job("validate", b["cell"], b)
        self.job("seal", "once")
        seal = read_json(self.root / "sealed.json")
        self.assertEqual(seal["amendment_sha256"], digest(self.review["manifest"]))
        import test_sufficiency as scientific
        with patch("data_contract.load_project", side_effect=scientific.loader), patch(
            "data_contract.baseline_predictions",
            return_value=(scientific.np.asarray([.1, .9, .1, .9]), {"fixture": True}),
        ):
            for b in batches:
                if b["split"] == "test":
                    self.job("test", b["cell"], b)
        write_json(self.prior.directory / "worker-status.json", {"status": "succeeded"})
        with patch.object(fixtures.resolution.previous, "annotate_report",
                          wraps=fixtures.resolution.previous.annotate_report) as previous_annotation:
            report = self.job("report", "final")["result"]
        previous_annotation.assert_called_once_with(self.root)
        self.assertTrue(report["complete"])
        self.assertEqual(len(report["cells"]), 8)
        self.assertEqual(report["scoring_amendment"]["manifest"]["policy"], policy.POLICY)
        self.assertIn("pilot_retry_replacements", report)
        self.assertTrue(report["protocol_amended"])
        self.assertGreater(report["numeric_adjustments"]["count"], 0)

    def test_maximum_verified_retries_fit_per_row_envelope(self):
        self.activate()
        self.install()
        data = policy.evaluation.inputs(self.root, "validate")
        batches = [b for b in policy.batches(data[4], data[0])
                   if b["split"] == "validation" and b["cell"] in {policy.cell_key(*c) for c in policy.PILOT}]
        self.job("validate", "cached", batches[0])
        error = self.prior.fixture.fixture.evaluation.openai.APIStatusError("private")
        error.status_code = 429
        error.response = NS(headers={"retry-after": "0"})
        response = self.client.chat.completions.create.return_value
        self.client.chat.completions.create.side_effect = [error, error, response] * batches[1]["rows"]
        costs = []
        begin, finish = AmendedLedger.begin, AmendedLedger.finish
        def measured_begin(ledger, *args, **kwargs):
            ledger.test_start = ledger.store.budget.used
            return begin(ledger, *args, **kwargs)
        def measured_finish(ledger, *args, **kwargs):
            value = finish(ledger, *args, **kwargs)
            # Four preceding authorized() reads belong to each logical row too.
            costs.append(ledger.store.budget.used - ledger.test_start + 4)
            return value
        with patch.object(AmendedLedger, "begin", measured_begin), patch.object(
            AmendedLedger, "finish", measured_finish
        ):
            result = self.job("validate", "three-attempts", batches[1])
        self.assertEqual(result["model_requests"], batches[1]["rows"] * 3)
        self.assertEqual(len(costs), batches[1]["rows"])
        self.assertLessEqual(max(costs), 3 * 40)
        captures = list((self.root / "jobs/amended-validate-three-attempts/numeric-responses").glob("*.json"))
        self.assertEqual(len(captures), batches[1]["rows"])
        self.assertTrue(all(read_json(p)["attempt"] == 3 for p in captures))

    def test_late_receipt_race_and_lost_commit_never_replay(self):
        original = copy.deepcopy(self.store.storage.rows)
        transaction = self.store.transaction
        identity = self.review["captured"]
        receipt = amendment.SufficiencyLedger._key(identity["run"], identity["operation"] + ":1", "receipt")
        def race(changes):
            if any(k.startswith("sufficiency-amendment:") for k, _, _ in changes):
                transaction([(receipt, {"late": True}, None)])
            transaction(changes)
        with patch.object(self.store, "transaction", side_effect=race), self.assertRaises(ControlError):
            self.activate()
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [identity["run"], identity["operation"]])
        self.store.storage.rows = original
        self.directory = self.root / "jobs/lost-activation"
        self.directory.mkdir()
        def lose(changes):
            transaction(changes)
            if any(k.startswith("sufficiency-amendment:") for k, _, _ in changes):
                raise RuntimeError("lost commit response")
        with patch.object(self.store, "transaction", side_effect=lose), self.assertRaises(RuntimeError):
            self.activate()
        self.assertFalse((self.directory / "result.json").exists())
        with self.assertRaises(ControlError):
            self.activate()
        self.client.chat.completions.create.assert_not_called()

    def test_wrong_next_batch_and_large_positive_stop_without_resampling(self):
        self.activate()
        self.install()
        data = policy.evaluation.inputs(self.root, "validate")
        batches = [b for b in policy.batches(data[4], data[0])
                   if b["split"] == "validation" and b["cell"] in {policy.cell_key(*c) for c in policy.PILOT}]
        with self.assertRaisesRegex(ControlError, "next batch"):
            self.job("validate", "wrong-next", batches[1])
        self.client.chat.completions.create.assert_not_called()
        self.job("validate", "correct-next", batches[0])
        response = self.client.chat.completions.create.return_value
        response.choices[0].logprobs.content[0].top_logprobs[0].logprob = .001
        with self.assertRaises(ControlError):
            self.job("validate", "large-positive", batches[1])
        self.client.chat.completions.create.assert_called_once()
        self.assertIsNotNone(self.store.storage.rows[ROOT][0]["pending"])
        self.assertEqual(len(list((self.root / "jobs/amended-validate-large-positive/numeric-responses").glob("*.json"))), 1)

    def test_local_result_failure_leaves_activation_unconfirmed_and_unreplayable(self):
        exclusive = amendment.exclusive_json
        def fail(path, value):
            if path.name == "local-result.json":
                raise OSError("disk failure")
            exclusive(path, value)
        with patch.object(amendment, "exclusive_json", side_effect=fail), self.assertRaises(OSError):
            self.activate()
        self.assertFalse((self.directory / "result.json").exists())
        self.assertFalse((self.root / "scoring-amendment.json").exists())
        with self.assertRaises(ControlError):
            self.activate()

    def test_stale_owner_final_transaction_is_fenced(self):
        transaction = self.store.transaction
        def steal(changes):
            if any(k.startswith("sufficiency-amendment:") for k, _, _ in changes):
                state, etag = self.store.get(ROOT)
                state["epoch"] = "different-owner"
                transaction([(ROOT, state, etag)])
            transaction(changes)
        with patch.object(self.store, "transaction", side_effect=steal), self.assertRaises(ControlError):
            self.activate()
        identity = self.review["captured"]
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [identity["run"], identity["operation"]])
        self.assertFalse((self.directory / "result.json").exists())

    def test_partial_local_installation_resumes_only_from_same_receipt(self):
        self.activate()
        self.install()
        target = self.root / "scoring-amendment.json"
        target.unlink()
        self.store.authenticate.reset_mock()
        amendment.install(self.root, self.path)
        self.assertEqual(read_json(target), read_json(self.directory / "result.json")["record"])
        self.store.authenticate.assert_not_called()
        before = (self.control / "cloud-approval.json").read_bytes()
        write_json(self.directory / "worker-status.json", {"status": "failed"})
        with self.assertRaises(ControlError):
            amendment.install(self.root, self.path)
        self.assertEqual((self.control / "cloud-approval.json").read_bytes(), before)

    def test_capacity_and_credit_failure_preserve_pending_and_operation(self):
        before = copy.deepcopy(self.store.storage.rows)
        identity = self.review["captured"]
        opkey = amendment.SufficiencyLedger._key(identity["run"], identity["operation"])
        for low_credit in (False, True):
            self.store.storage.rows = copy.deepcopy(before)
            if low_credit:
                self.review["remaining_credit_usd"] = "21"
            else:
                state = self.store.storage.rows[ROOT][0]
                state["io_reserved"] = state["storage"]["max_requests"] - 100
            with self.subTest(low_credit=low_credit), self.assertRaises(ControlError):
                self.activate()
            self.assertEqual(self.store.storage.rows[opkey], before[opkey])
            self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [identity["run"], identity["operation"]])

    def test_policy_drift_and_raw_persistence_failure_prevent_scoring(self):
        self.activate()
        self.install()
        record = read_json(self.root / "scoring-amendment.json")
        write_json(self.root / "scoring-amendment.json", {**record, "manifest": {**record["manifest"], "changed": True}})
        with self.assertRaises(ControlError):
            runtime.installed(self.root)
        write_json(self.root / "scoring-amendment.json", record)
        data = policy.evaluation.inputs(self.root, "validate")
        batches = [b for b in policy.batches(data[4], data[0])
                   if b["split"] == "validation" and b["cell"] in {policy.cell_key(*c) for c in policy.PILOT}]
        self.job("validate", "cached-before-write-failure", batches[0])
        exclusive = runtime.exclusive_json
        def fail(path, value):
            if path.parent.name == "numeric-responses":
                raise OSError("disk failure")
            exclusive(path, value)
        with patch.object(runtime, "exclusive_json", side_effect=fail), patch.object(
            policy, "adjust", wraps=policy.adjust
        ) as adjust, self.assertRaises(policy.numeric.CaptureError):
            self.job("validate", "write-failure", batches[1])
        adjust.assert_not_called()
        self.client.chat.completions.create.assert_called_once()
        self.assertIsNotNone(self.store.storage.rows[ROOT][0]["pending"])


if __name__ == "__main__":
    unittest.main()
