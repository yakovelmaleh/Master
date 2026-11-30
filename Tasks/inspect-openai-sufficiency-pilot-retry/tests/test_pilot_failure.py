import copy
from contextlib import redirect_stdout
from datetime import datetime, timezone
import importlib.util
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
import pilot_failure as policy
import numeric_evaluation
from cloud_control import ControlError, ROOT, RequestBudget
from protocol import digest, file_hash, read_json, write_json

spec = importlib.util.spec_from_file_location(
    "pilot_numeric_fixtures", TASK.parent / "run-openai-sufficiency-evaluation/tests/test_evaluation.py",
)
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class PilotFailureTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EvaluationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.store, self.client = self.fixture.root, self.fixture.store, self.fixture.client
        self.run = fixtures.fixtures.study_id(self.root)
        patcher = patch.object(policy, "InspectionStore", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def failed_job(self):
        old = self.fixture.approved("validate", "pilot-02")
        old["expires_at"] = "2027-01-01T00:00:00Z"
        self.historical = self.root.parent / "historical-review.json"
        write_json(self.historical, old)
        good = self.client.chat.completions.create.return_value
        bad = copy.deepcopy(good)
        bad.choices[0].logprobs.content[0].top_logprobs[0].logprob = 1e-12
        self.client.chat.completions.create.side_effect = [good, good, bad]
        with self.assertRaisesRegex(ValueError, "Invalid class log probability"):
            self.fixture.execute(old)
        self.directory = self.root / "jobs/eval-validate-pilot-02"
        script = self.directory / "submit.sbatch"
        script.write_text("#!/bin/sh\n")
        write_json(self.directory / "submission.json", {
            "schema": "openai-sufficiency-cluster-job-v1", "status": "submitted",
            "job_id": "24583776", "stage": "eval-validate", "job_label": "pilot-02",
            "cloud_access": True, "evaluation_approved": True, "study_sha256": old["study_sha256"],
            "script_sha256": file_hash(script),
            "evaluation_review": policy.evaluation.queued_review(self.root, self.historical, "validate", "pilot-02"),
        })
        write_json(self.directory / "worker.started", {"job_id": "24583776"})
        write_json(self.directory / "worker-status.json", {
            "status": "failed", "error_type": "CalledProcessError", "job_id": "24583776", "cloud_access": True,
        })
        write_json(self.directory / "evaluation.started", {"review_sha256": digest(old)})
        write_json(self.directory / "failure.json",
                   {"error_type": "ValueError", "cloud_access_may_have_occurred": True})
        review = policy.template(self.root, self.historical)
        review.update(remaining_credit_usd="100", expires_at="2098-01-01T00:00:00Z",
                      execution_approved=True, checks={k: True for k in policy.CHECKS})
        self.client.reset_mock()
        self.fixture.openai.OpenAI.reset_mock()
        return review

    def inspect(self, review):
        self.store.budget = policy.InspectionBudget(100)
        return policy.inspect(self.root, review, self.store)

    def numeric_review(self, label="numeric-01"):
        value = numeric_evaluation.template(self.root, label)
        value["evaluation"].update(remaining_credit_usd="100", expires_at="2098-01-01T00:00:00Z",
                                   execution_approved=True, checks={k: True for k in policy.evaluation.CHECKS})
        value["numeric_capture_approved"] = True
        return value

    def evaluate(self, review, suffix=""):
        directory = self.root / "jobs" / (policy.NUMERIC + "-" + review["evaluation"]["job_label"] + suffix)
        directory.mkdir(parents=True)
        self.store.budget = RequestBudget(review["evaluation"]["storage_request_limit"])
        return numeric_evaluation.execute(self.root, review, directory)

    def test_expired_history_is_evidence_but_live_permission_must_be_fresh(self):
        review = self.failed_job()
        before = copy.deepcopy(self.store.storage.rows)
        with patch("cloud_control.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2028, 1, 1, tzinfo=timezone.utc)
            with self.assertRaisesRegex(ControlError, "expired"):
                policy.evaluation.validate_review(self.root, read_json(self.historical))
            result = self.inspect(review)
            expired = {**review, "expires_at": "2027-01-01T00:00:00Z"}
            with self.assertRaisesRegex(ControlError, "expired"):
                policy.validate_review(self.root, expired)
        self.assertEqual(result["context"]["failed_job_id"], "24583776")
        self.assertTrue(result["context"]["operations"][1].endswith("-2"))
        self.assertTrue(result["pending_matches_failure"])
        self.assertFalse(result["failed_receipt_present"])
        self.assertFalse(result["original_numeric_value_recovered"])
        self.assertFalse(result["authorizes_continuation"])
        self.assertLessEqual(result["storage_requests_used"], 100)
        after = self.store.storage.rows
        self.assertEqual(set(before), set(after))
        for key in before:
            if key != ROOT:
                self.assertEqual(before[key], after[key])
        for key in before[ROOT][0]:
            if key not in ("epoch", "sessions", "io_reserved"):
                self.assertEqual(before[ROOT][0][key], after[ROOT][0][key])
        self.assertEqual(after[ROOT][0]["io_reserved"], before[ROOT][0]["io_reserved"] + 100)
        self.assertEqual(after[ROOT][0]["sessions"], before[ROOT][0]["sessions"] + 1)
        self.fixture.openai.OpenAI.assert_not_called()
        self.client.chat.completions.create.assert_not_called()

    def test_changed_historical_review_evidence_or_live_scope_blocks_before_cloud(self):
        review = self.failed_job()
        for mutation in (
            {"storage_request_limit": 101}, {"model_calls": 1}, {"execution_approved": False},
            {"checks": {}}, {"helpers": {}},
        ):
            with self.subTest(mutation=mutation), self.assertRaises(ControlError):
                policy.validate_review(self.root, {**review, **mutation})
        old = read_json(self.historical)
        write_json(self.historical, {**old, "expires_at": "2098-01-01T00:00:00Z"})
        with self.assertRaises(ControlError):
            policy.validate_review(self.root, review)
        write_json(self.historical, old)
        path = self.directory / "responses/validation-Jira-20-text-2-1.json"
        response = read_json(path)
        write_json(path, {**response, "request_sha256": "wrong"})
        with self.assertRaises(ControlError):
            policy.validate_review(self.root, review)

    def test_receipt_presence_is_reported_without_consuming_or_clearing_pending(self):
        review = self.failed_job()
        name = review["context"]["operations"][1]
        key = policy.SufficiencyLedger._key(self.run, name + ":1", "receipt")
        self.store.transaction([(key, {"request_sha256": review["context"]["request_sha256"][name],
                                      "result": {"unreviewed": True}}, None)])
        before = copy.deepcopy(self.store.storage.rows[key])
        value = self.inspect(review)
        self.assertTrue(value["failed_receipt_present"])
        self.assertEqual(self.store.storage.rows[key], before)
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, name])

    def test_snapshot_race_and_changed_cloud_grant_fail_closed(self):
        review = self.failed_job()
        key = policy.SufficiencyLedger._key(self.run, "validate:pilot-02", "sufficiency-evaluation-job")
        self.store.storage.rows[key][0]["review"]["remaining_credit_usd"] = "99"
        with self.assertRaisesRegex(ControlError, "grant"):
            self.inspect(review)
        self.store.storage.rows[key][0]["review"] = read_json(self.historical)
        original = self.store.get
        reads = 0
        def changed(k):
            nonlocal reads
            value = original(k)
            if k == key:
                reads += 1
                if reads == 2:
                    return value[0], "changed-etag"
            return value
        with patch.object(self.store, "get", side_effect=changed), self.assertRaisesRegex(ControlError, "Snapshot changed"):
            self.inspect(review)

    def test_current_model_expiry_and_insufficient_storage_still_block(self):
        review = self.failed_job()
        with patch.object(policy.evaluation, "check_approval", side_effect=ValueError("model expired")):
            with self.assertRaisesRegex(ValueError, "model expired"):
                policy.validate_review(self.root, review)
        state = self.store.storage.rows[ROOT][0]
        state["sessions"] = state["storage"]["max_sessions"]
        with self.assertRaises(ControlError):
            self.inspect(review)
        self.client.chat.completions.create.assert_not_called()

    def test_numeric_capture_is_in_real_batch_path_and_preserves_scores_requests_and_io(self):
        review = self.numeric_review()
        value = self.evaluate(review)
        self.assertTrue(value["result"]["cell_complete"])
        self.assertEqual(value["model_requests"], 4)
        directory = self.root / "jobs/numeric-validate-numeric-01"
        files = sorted((directory / "numeric-responses").glob("*.json"))
        self.assertEqual(len(files), 4)
        rows = read_json(self.root / "batches/validation/Jira-20-text/0.json")
        expected = policy.numeric.positive_score(self.client.chat.completions.create.return_value)["score"]
        self.assertTrue(all(row["score"] == expected for row in rows))
        for index, path in enumerate(files):
            value = read_json(path)
            self.assertEqual(value["operation"], f"validation-Jira-20-text-{index}")
            self.assertEqual(value["attempt"], 1)
            self.assertTrue(value["numeric"]["capture_complete"])
        records, _ = policy.evaluation.runner.partition(self.root, "Jira-20-text", "validation")
        self.assertEqual([call.kwargs["messages"] for call in self.client.chat.completions.create.call_args_list],
                         [r["messages"] for r in records])
        grant = self.store.storage.rows[
            policy.SufficiencyLedger._key(self.run, "validate:numeric-01", "sufficiency-evaluation-job")
        ][0]
        self.assertEqual(grant["review"]["numeric_policy_sha256"], digest(review))
        # The next cell also reads the first cell's completed marker.
        used = self.store.budget.used
        plain = self.fixture.job("validate", "plain-structured")
        self.assertLessEqual(used, plain["storage_requests_used"])

    def test_invalid_values_are_saved_exactly_and_never_accepted_or_retried(self):
        review = self.numeric_review()
        response = self.client.chat.completions.create.return_value
        response.choices[0].logprobs.content[0].top_logprobs[0].logprob = 1e-12
        with self.assertRaisesRegex(ValueError, "Invalid class log probability"):
            self.evaluate(review)
        path = self.root / "jobs/numeric-validate-numeric-01/numeric-responses/validation-Jira-20-text-0-1.json"
        entries = read_json(path)["numeric"]["class_logprobs"]
        self.assertTrue(any(v["logprob"].get("hex") == (1e-12).hex() for v in entries))
        self.client.chat.completions.create.assert_called_once()
        self.assertIsNotNone(self.store.storage.rows[ROOT][0]["pending"])
        self.assertFalse((path.parent.parent / "result.json").exists())
        self.assertFalse((self.root / "batches/validation/Jira-20-text/0.json").exists())

    def test_numeric_persistence_failure_stops_before_scoring_and_retains_dispatch(self):
        review = self.numeric_review()
        with patch.object(policy.numeric, "exclusive_json", side_effect=OSError("disk full")), patch(
            "backend.positive_score", side_effect=AssertionError("must not score")
        ) as scorer:
            with self.assertRaises(policy.numeric.CaptureError):
                self.evaluate(review)
        scorer.assert_not_called()
        self.client.chat.completions.create.assert_called_once()
        self.assertIsNotNone(self.store.storage.rows[ROOT][0]["pending"])

    def test_numeric_capture_preserves_verified_429_retry_and_exact_attempt_number(self):
        review = self.numeric_review()
        rejected = self.fixture.openai.APIStatusError()
        rejected.status_code = 429
        response = self.client.chat.completions.create.return_value
        self.client.chat.completions.create.side_effect = [rejected, response, response, response, response]
        with patch("cloud_control.time.sleep"):
            result = self.evaluate(review)
        directory = self.root / "jobs/numeric-validate-numeric-01/numeric-responses"
        self.assertFalse((directory / "validation-Jira-20-text-0-1.json").exists())
        self.assertEqual(read_json(directory / "validation-Jira-20-text-0-2.json")["attempt"], 2)
        self.assertEqual(result["model_requests"], 5)
        self.assertEqual(read_json(self.root / "batches/validation/Jira-20-text/0.json")[0]["attempts"], 2)

    def test_numeric_review_cannot_enable_capture_without_exact_separate_consent(self):
        review = self.numeric_review()
        for mutation in ({"numeric_capture_approved": False}, {"helpers": {}}, {"stage": policy.INSPECT}):
            with self.subTest(mutation=mutation), self.assertRaises(ControlError):
                numeric_evaluation.validate_review(self.root, {**review, **mutation})
        review["evaluation"]["expires_at"] = "2000-01-01T00:00:00Z"
        with self.assertRaises(ControlError):
            numeric_evaluation.validate_review(self.root, review)
        self.client.chat.completions.create.assert_not_called()

    def test_pending_failure_cannot_be_bypassed_by_numeric_stage(self):
        self.failed_job()
        review = self.numeric_review()
        with self.assertRaisesRegex(ControlError, "Pending outcome"):
            self.evaluate(review)
        self.client.chat.completions.create.assert_not_called()

    def test_lost_grant_and_replay_cannot_send_a_model_request(self):
        review = self.numeric_review()
        transaction = self.store.transaction
        def lose(changes):
            transaction(changes)
            if any(k.startswith("sufficiency-evaluation-job:") for k, _, _ in changes):
                raise RuntimeError("lost commit")
        with patch.object(self.store, "transaction", side_effect=lose), self.assertRaises(RuntimeError):
            self.evaluate(review)
        self.client.chat.completions.create.assert_not_called()
        with self.assertRaisesRegex(ControlError, "already consumed"):
            self.evaluate(review, "-other-directory")
        self.client.chat.completions.create.assert_not_called()

    def test_cli_inspection_is_one_use_and_template_is_not_execution_permission(self):
        review = self.failed_job()
        template_path = self.root.parent / "template.json"
        with redirect_stdout(io.StringIO()):
            policy.main(["template", "--root", str(self.root), "--stage", policy.INSPECT,
                         "--historical-review", str(self.historical), "--output", str(template_path)])
        with self.assertRaises(ControlError):
            policy.validate_review(self.root, read_json(template_path))
        path = self.root.parent / "approved-inspection.json"
        write_json(path, review)
        args = ["execute", "--root", str(self.root), "--review", str(path),
                "--execute-approved-pilot-diagnostics"]
        self.store.budget = policy.InspectionBudget(100)
        with redirect_stdout(io.StringIO()):
            policy.main(args)
        with self.assertRaises(FileExistsError):
            policy.main(args)
        self.fixture.openai.OpenAI.assert_not_called()


if __name__ == "__main__":
    unittest.main()
