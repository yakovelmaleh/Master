import copy
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
from pathlib import Path
import sys
import time
from unittest.mock import Mock, patch
import unittest

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
import validation_diagnostic as shot
from cloud_control import ControlError, ROOT
from protocol import file_hash, read_json, write_json

spec = importlib.util.spec_from_file_location(
    "validation_inspection_fixture", TASK.parent / "inspect-openai-sufficiency-validation/tests/test_inspection.py",
)
inspections = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inspections)


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.fixture = inspections.InspectionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.evaluation = self.fixture.fixture
        self.config = self.evaluation.config
        self.inspection_path = self.fixture.review_path
        directory = self.root / "jobs" / shot.inspection.STAGE
        directory.mkdir(parents=True)
        script = directory / "submit.sbatch"
        script.write_text("#!/bin/sh\n")
        write_json(directory / "submission.json", {
            "status": "submitted", "job_id": "24573829", "stage": shot.inspection.STAGE,
            "validation_inspection_approved": True, "script_sha256": file_hash(script),
            "validation_inspection_review": shot.inspection.queued_review(self.root, self.inspection_path),
        })
        write_json(directory / "worker.started", {"job_id": "24573829"})
        with patch.object(shot.inspection, "InspectionStore", return_value=self.store), redirect_stdout(io.StringIO()):
            shot.inspection.main(["execute", "--root", str(self.root), "--review", str(self.inspection_path),
                                  "--execute-approved-validation-inspection"])
        report = read_json(directory / "inspection.json")
        write_json(directory / "worker-status.json", {
            "status": "succeeded", "job_id": "24573829", "model_calls": 0,
            "inspection_requests_used": report["inspection_requests_used"], "authorizes_continuation": False,
        })
        self.review = shot.template(self.root, self.inspection_path)
        self.review.update(remaining_credit_usd="100", expires_at="2096-01-01T00:00:00Z",
                           execution_approved=True, checks={key: True for key in shot.CHECKS})
        self.directory = self.root / "jobs" / shot.STAGE
        self.directory.mkdir(parents=True)
        self.client = Mock()
        response = shot.numeric.synthetic_response("valid")
        response.model = self.config["model"]
        self.client.chat.completions.create.return_value = response
        self.sdk = self.evaluation.openai
        self.sdk.OpenAI.return_value = self.client
        self.sdk.OpenAI.reset_mock()
        constructor = patch.object(shot, "InspectionStore", return_value=self.store)
        constructor.start()
        self.addCleanup(constructor.stop)
        self.fixture.reset_budget()
        self.run, self.name = self.review["context"]["run"], self.review["context"]["operation"]
        self.opkey = shot.SufficiencyLedger._key(self.run, self.name)
        self.attempt1 = shot.SufficiencyLedger._key(self.run, self.name + ":1", "attempt")

    def execute(self):
        return shot.execute(self.root, self.review, self.directory)

    def test_one_call_keeps_pending_money_original_attempt_and_all_normal_receipts(self):
        before = copy.deepcopy(self.store.storage.rows)
        local = {p: p.read_bytes() for p in self.fixture.failed.rglob("*") if p.is_file()}
        result = self.execute()
        pair = shot.inspection.evaluation.runner.partition(self.root, shot.inspection.CELL, "validation")[0][1]["messages"]
        self.client.chat.completions.create.assert_called_once_with(
            model=self.evaluation.fixture.approval()["base_deployment"], messages=pair,
            temperature=1, seed=self.config["seed"], max_tokens=1, logprobs=True,
            top_logprobs=self.config["top_logprobs"],
        )
        self.assertEqual(self.sdk.OpenAI.call_args.kwargs["max_retries"], 0)
        self.assertEqual(self.sdk.OpenAI.call_args.kwargs["timeout"], 60)
        self.assertTrue(result["scorable_response"])
        self.assertTrue(result["diagnostic_only"])
        self.assertFalse(result["study_response_accepted"])
        self.assertFalse(result["authorizes_continuation"])
        self.assertFalse(result["original_numeric_values_recovered"])
        self.assertEqual(result["model_requests"], 1)
        self.assertLessEqual(result["storage_requests_used"], 100)
        after = self.store.storage.rows
        for key in before:
            if key not in (ROOT, self.opkey):
                self.assertEqual(before[key], after[key], key)
        for key in before[ROOT][0]:
            if key not in ("epoch", "sessions", "io_reserved"):
                self.assertEqual(before[ROOT][0][key], after[ROOT][0][key], key)
        self.assertEqual(after[ROOT][0]["sessions"], before[ROOT][0]["sessions"] + 1)
        self.assertEqual(after[ROOT][0]["io_reserved"], before[ROOT][0]["io_reserved"] + 100)
        self.assertEqual(after[self.opkey][0]["reserved"], before[self.opkey][0]["reserved"])
        self.assertEqual(after[self.opkey][0]["status"], "dispatched")
        self.assertEqual(after[self.opkey][0]["attempts"], 2)
        self.assertIsNone(after[self.opkey][0].get("result"))
        self.assertEqual({k for k in before if k.startswith("receipt:")}, {k for k in after if k.startswith("receipt:")})
        self.assertEqual(local, {p: p.read_bytes() for p in self.fixture.failed.rglob("*") if p.is_file()})
        numeric = read_json(self.directory / "numeric-response.json")
        self.assertEqual(numeric["captured"]["attempt"], 2)
        self.assertEqual(numeric["captured"]["request_sha256"], before[self.opkey][0]["request_sha256"])

    def test_invalid_numeric_value_is_persisted_before_unchanged_scorer(self):
        response = shot.numeric.synthetic_response("tiny-positive")
        response.model = self.config["model"]
        self.client.chat.completions.create.return_value = response
        real_score = shot.numeric.positive_score
        def score(value):
            self.assertTrue((self.directory / "numeric-response.json").exists())
            return real_score(value)
        with patch("backend.positive_score", side_effect=score):
            result = self.execute()
        self.assertEqual(result["reason"], "invalid_logprob")
        self.assertFalse(result["scorable_response"])
        self.assertIsNone(result["valid_response"])
        zero = next(entry for entry in result["numeric_evidence"]["class_logprobs"] if entry["label"] == "0")
        self.assertEqual(zero["logprob"]["value"], "1e-12")
        self.assertEqual(zero["logprob"]["category"], "positive")
        self.client.chat.completions.create.assert_called_once()

    def test_replay_from_another_directory_cannot_reuse_the_grant(self):
        self.execute()
        self.fixture.reset_budget()
        self.directory = self.root / "jobs/copied-diagnostic"
        self.directory.mkdir()
        with self.assertRaisesRegex(ControlError, "Authority changed"):
            self.execute()
        self.client.chat.completions.create.assert_called_once()

    def test_lost_grant_commit_response_leaves_attempt2_without_model_call(self):
        transaction = self.store.transaction
        def lose(changes):
            transaction(changes)
            if any(key.startswith("sufficiency-validation-grant:") for key, _, _ in changes):
                raise RuntimeError("lost grant response")
        before = copy.deepcopy(self.store.storage.rows[self.attempt1])
        with patch.object(self.store, "transaction", side_effect=lose), self.assertRaises(RuntimeError):
            self.execute()
        self.client.chat.completions.create.assert_not_called()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["attempts"], 2)
        self.assertEqual(self.store.storage.rows[self.attempt1], before)
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, self.name])

    def test_conditional_grant_conflict_prevents_dispatch(self):
        transaction = self.store.transaction
        before = copy.deepcopy(self.store.storage.rows[self.opkey])
        def conflict(changes):
            if any(key.startswith("sufficiency-validation-grant:") for key, _, _ in changes):
                raise ControlError("conditional conflict")
            transaction(changes)
        with patch.object(self.store, "transaction", side_effect=conflict), self.assertRaisesRegex(
            ControlError, "conditional conflict"
        ):
            self.execute()
        self.client.chat.completions.create.assert_not_called()
        self.assertEqual(self.store.storage.rows[self.opkey], before)

    def test_receipt_arriving_since_inspection_prevents_grant(self):
        self.store.transaction([(self.fixture.receiptkey, {"request_sha256": "late"}, None)])
        self.fixture.reset_budget()
        with self.assertRaisesRegex(ControlError, "snapshot changed"):
            self.execute()
        self.client.chat.completions.create.assert_not_called()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["attempts"], 1)

    def test_lost_diagnostic_commit_retains_local_evidence_and_no_completion(self):
        transaction = self.store.transaction
        def lose(changes):
            transaction(changes)
            if any(key.startswith("sufficiency-validation-diagnostic:") for key, _, _ in changes):
                raise RuntimeError("lost diagnostic response")
        with patch.object(self.store, "transaction", side_effect=lose), self.assertRaises(RuntimeError):
            self.execute()
        self.assertTrue((self.directory / "local-diagnostic.json").exists())
        self.assertFalse((self.directory / "diagnostic.json").exists())
        self.assertEqual(self.store.storage.rows[self.opkey][0]["status"], "dispatched")
        self.client.chat.completions.create.assert_called_once()

    def test_late_receipt_after_grant_stops_before_sdk_call(self):
        original = shot.grant
        def late(ledger, review, report):
            captured = original(ledger, review, report)
            self.store.transaction([(shot.SufficiencyLedger._key(self.run, self.name + ":1", "receipt"), {
                "request_sha256": captured["request_sha256"],
            }, None)])
            return captured
        with patch.object(shot, "grant", side_effect=late):
            result = self.execute()
        self.assertEqual(result["model_requests"], 0)
        self.client.chat.completions.create.assert_not_called()
        self.assertTrue(result["pending_retained"])

    def test_numeric_persistence_failure_prevents_scoring(self):
        save = shot.exclusive_json
        def failed(path, value):
            if path.name == "numeric-response.json":
                raise OSError("PRIVATE")
            save(path, value)
        with patch.object(shot, "exclusive_json", side_effect=failed), patch("backend.positive_score") as score:
            result = self.execute()
            score.assert_not_called()
        self.assertFalse(result["scorable_response"])
        self.assertEqual(result["reason"], "diagnostic_persistence_failed")
        self.assertNotIn("PRIVATE", str(result))
        self.client.chat.completions.create.assert_called_once()

    def test_429_and_500_and_timeout_have_no_automatic_retry(self):
        before = copy.deepcopy(self.store.storage.rows)
        for status in (429, 500, None):
            with self.subTest(status=status):
                self.store.storage.rows = copy.deepcopy(before)
                self.fixture.reset_budget()
                self.directory = self.root / "jobs" / ("http-" + str(status))
                self.directory.mkdir()
                error = self.sdk.APIStatusError("PRIVATE") if status else TimeoutError("PRIVATE")
                if status:
                    error.status_code = status
                    error.response = type("Response", (), {"headers": {"retry-after": "0"}})()
                self.client.chat.completions.create.reset_mock()
                self.client.chat.completions.create.side_effect = error
                result = self.execute()
                self.client.chat.completions.create.assert_called_once()
                self.assertEqual(result["http_status"], status)
                self.assertFalse(result["scorable_response"])
                self.assertIsNone(result["numeric_evidence"])
                self.assertNotIn("PRIVATE", str(result))

    def test_token_acquisition_is_prelease_and_expiry_stops_before_grant(self):
        token_call = self.evaluation.credential.__enter__.return_value.get_token
        token_call.reset_mock()
        events, acquire = [], self.store.acquire
        token_call.side_effect = lambda *args: events.append("model-token") or token_call.return_value
        def acquiring():
            events.append("lease")
            token_call.return_value.expires_on = time.time() + 100
            return acquire()
        with patch.object(self.store, "authenticate", side_effect=lambda: events.append("storage-tokens")), patch.object(
            self.store, "acquire", side_effect=acquiring
        ), self.assertRaisesRegex(ControlError, "no refresh"):
            self.execute()
        self.assertEqual(events, ["storage-tokens", "model-token", "lease"])
        token_call.assert_called_once()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["attempts"], 1)
        self.client.chat.completions.create.assert_not_called()

    def test_review_change_or_snapshot_change_is_not_execution_permission(self):
        for field, value in (("max_new_model_requests", 2), ("storage_request_limit", 101),
                             ("expires_at", "2000-01-01T00:00:00Z"), ("remaining_credit_usd", "20"),
                             ("original_attempt_allowance_usd", "0")):
            with self.subTest(field=field), self.assertRaises(ControlError):
                shot.validate_review(self.root, {**self.review, field: value})
        with patch.object(shot.inspection, "implementation_hash", return_value="changed"), self.assertRaises(ControlError):
            shot.validate_review(self.root, self.review)
        state, etag = self.store.get(ROOT)
        self.store.transaction([(ROOT, state, etag)])
        self.fixture.reset_budget()
        with self.assertRaisesRegex(ControlError, "Authority changed"):
            self.execute()
        self.client.chat.completions.create.assert_not_called()

    def test_stale_owner_cannot_publish_a_returned_diagnostic(self):
        response = self.client.chat.completions.create.return_value
        def changed(**kwargs):
            state, etag = self.store.get(ROOT)
            self.store.transaction([(ROOT, {**state, "epoch": "other-owner"}, etag)])
            return response
        self.client.chat.completions.create.side_effect = changed
        with self.assertRaisesRegex(ControlError, "ownership"):
            self.execute()
        self.client.chat.completions.create.assert_called_once()
        self.assertTrue((self.directory / "local-diagnostic.json").exists())
        self.assertFalse((self.directory / "diagnostic.json").exists())
        self.assertEqual(self.store.storage.rows[self.opkey][0]["status"], "dispatched")

    def test_nonfinite_values_remain_strict_json_diagnostic_data(self):
        before = copy.deepcopy(self.store.storage.rows)
        for case, category in (("nan", "nan"), ("positive-infinity", "positive_infinity"),
                               ("negative-infinity", "negative_infinity")):
            with self.subTest(case=case):
                self.store.storage.rows = copy.deepcopy(before)
                self.fixture.reset_budget()
                self.directory = self.root / "jobs" / case
                self.directory.mkdir()
                response = shot.numeric.synthetic_response(case)
                response.model = self.config["model"]
                self.client.chat.completions.create.return_value = response
                result = self.execute()
                self.assertEqual(result["reason"], "invalid_logprob")
                self.assertFalse(result["scorable_response"])
                saved = read_json(self.directory / "diagnostic.json")
                zero = next(entry for entry in saved["numeric_evidence"]["class_logprobs"] if entry["label"] == "0")
                self.assertEqual(zero["logprob"]["category"], category)
                self.assertIsInstance(zero["logprob"]["value"], str)

    def test_current_credit_cannot_be_overridden_by_older_approvals(self):
        self.review["remaining_credit_usd"] = "21"
        with self.assertRaisesRegex(ControlError, "credit"):
            self.execute()
        self.client.chat.completions.create.assert_not_called()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["attempts"], 1)

    def test_original_usage_over_allowance_or_insufficient_transport_tail_blocks_call(self):
        with patch.object(shot, "original_usage_cost", return_value=shot.money("100")), self.assertRaisesRegex(
            ControlError, "Original reported usage"
        ):
            shot.template(self.root, self.inspection_path)
        original = shot.grant
        def exhausted(ledger, review, report):
            ledger.store.budget.used = 75
            return original(ledger, review, report)
        with patch.object(shot, "grant", side_effect=exhausted), self.assertRaises(ControlError):
            self.execute()
        self.client.chat.completions.create.assert_not_called()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["attempts"], 1)

    def test_cli_offline_template_and_separate_consent_and_one_use_marker(self):
        output = self.root.parent / "diagnostic-template.json"
        with redirect_stdout(io.StringIO()):
            shot.main(["template", "--root", str(self.root), "--inspection-review", str(self.inspection_path),
                       "--output", str(output)])
        self.assertFalse(read_json(output)["execution_approved"])
        self.assertFalse(any(read_json(output)["checks"].values()))
        self.sdk.OpenAI.assert_not_called()
        path = self.root.parent / "diagnostic-approved.json"
        write_json(path, self.review)
        args = ["diagnose", "--root", str(self.root), "--review", str(path)]
        with patch.object(shot, "execute") as execute, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                shot.main(args)
            execute.assert_not_called()
            execute.side_effect = RuntimeError("uncertain outcome")
            with self.assertRaises(RuntimeError):
                shot.main([*args, "--execute-approved-validation-diagnostic"])
            with self.assertRaises(FileExistsError):
                shot.main([*args, "--execute-approved-validation-diagnostic"])
            execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
