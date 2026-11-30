import copy
from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
import pilot_diagnostic as shot
from cloud_control import ControlError, ROOT
from protocol import digest, file_hash, read_json, write_json

spec = importlib.util.spec_from_file_location(
    "pilot_retry_fixture", TASK.parent / "inspect-openai-sufficiency-pilot-retry/tests/test_pilot_failure.py",
)
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class PilotDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PilotFailureTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.store, self.client = self.fixture.root, self.fixture.store, self.fixture.client
        self.evaluation = self.fixture.fixture
        inspected = self.fixture.failed_job()
        self.inspection_path = self.root.parent / "new-inspection-approved.json"
        write_json(self.inspection_path, inspected)
        directory = self.root / "jobs" / shot.inspection.INSPECT
        directory.mkdir()
        script = directory / "submit.sbatch"
        script.write_text("#!/bin/sh\n")
        write_json(directory / "submission.json", {
            "status": "submitted", "job_id": "24648019", "stage": shot.inspection.INSPECT,
            "pilot_diagnostics_approved": True, "script_sha256": file_hash(script),
            "pilot_diagnostics_review": shot.inspection.queued_review(
                self.root, self.inspection_path, shot.inspection.INSPECT),
        })
        write_json(directory / "worker.started", {"job_id": "24648019"})
        self.store.budget = shot.inspection.InspectionBudget(100)
        with redirect_stdout(io.StringIO()):
            shot.inspection.main([
                "execute", "--root", str(self.root), "--review", str(self.inspection_path),
                "--execute-approved-pilot-diagnostics",
            ])
        write_json(directory / "worker-status.json", {
            "status": "succeeded", "job_id": "24648019", "stage": shot.inspection.INSPECT,
            "model_calls": 0, "pending_retained": True, "authorizes_continuation": False,
        })
        self.review = shot.template(self.root, self.inspection_path)
        self.review.update(remaining_credit_usd="100", expires_at="2097-01-01T00:00:00Z",
                           execution_approved=True, checks={k: True for k in shot.CHECKS})
        self.path = self.root.parent / "pilot-sample-approved.json"
        write_json(self.path, self.review)
        self.directory = self.root / "jobs" / shot.STAGE
        self.directory.mkdir()
        response = shot.inspection.numeric.synthetic_response("valid")
        response.model = self.evaluation.config["model"]
        self.client.chat.completions.create.side_effect = None
        self.client.chat.completions.create.return_value = response
        self.client.reset_mock()
        self.evaluation.credential.__enter__.return_value.get_token.reset_mock()
        self.run = self.review["context"]["run"]
        self.name = self.review["context"]["operations"][1]
        self.opkey = shot.SufficiencyLedger._key(self.run, self.name)
        self.attempt1 = shot.SufficiencyLedger._key(self.run, self.name + ":1", "attempt")

    def execute(self):
        self.store.budget = shot.inspection.InspectionBudget(100)
        return shot.execute(self.root, self.review, self.directory)

    def test_one_call_uses_exact_failed_row_and_preserves_every_original_reservation(self):
        before = copy.deepcopy(self.store.storage.rows)
        files = {p: p.read_bytes() for p in (self.root / "jobs/eval-validate-pilot-02").rglob("*") if p.is_file()}
        result = self.execute()
        cell, index = self.name[len("validation-"):].rsplit("-", 1)
        pair = shot.inspection.evaluation.runner.partition(self.root, cell, "validation")[0][int(index)]["messages"]
        self.client.chat.completions.create.assert_called_once_with(
            model=self.evaluation.fixture.approval()["base_deployment"], messages=pair,
            temperature=1, seed=self.evaluation.config["seed"], max_tokens=1, logprobs=True,
            top_logprobs=self.evaluation.config["top_logprobs"],
        )
        self.assertEqual(self.evaluation.openai.OpenAI.call_args.kwargs["max_retries"], 0)
        self.assertTrue(result["scorable_response"])
        self.assertTrue(result["diagnostic_only"])
        self.assertTrue(result["pending_retained"])
        self.assertFalse(result["study_response_accepted"])
        self.assertFalse(result["capacity_expanded"])
        self.assertFalse(result["authorizes_continuation"])
        self.assertEqual(result["model_requests"], 1)
        self.assertLessEqual(result["storage_requests_used"], 100)
        after = self.store.storage.rows
        for key in before:
            if key not in (ROOT, self.opkey):
                self.assertEqual(before[key], after[key], key)
        for key in before[ROOT][0]:
            if key not in ("epoch", "sessions", "io_reserved"):
                self.assertEqual(before[ROOT][0][key], after[ROOT][0][key], key)
        self.assertEqual(after[self.opkey][0]["reserved"], before[self.opkey][0]["reserved"])
        self.assertEqual(after[self.opkey][0]["status"], "dispatched")
        self.assertEqual(after[self.opkey][0]["attempts"], 2)
        self.assertIsNone(after[self.opkey][0].get("result"))
        self.assertEqual({k for k in before if k.startswith("receipt:")}, {k for k in after if k.startswith("receipt:")})
        self.assertEqual(files, {p: p.read_bytes() for p in (self.root / "jobs/eval-validate-pilot-02").rglob("*") if p.is_file()})

    def test_invalid_numeric_is_saved_before_unchanged_scorer_without_replacement(self):
        response = shot.inspection.numeric.synthetic_response("tiny-positive")
        response.model = self.evaluation.config["model"]
        self.client.chat.completions.create.return_value = response
        real = shot.inspection.numeric.positive_score
        def score(value):
            self.assertTrue((self.directory / "numeric-response.json").exists())
            return real(value)
        with patch("backend.positive_score", side_effect=score):
            result = self.execute()
        self.assertEqual(result["reason"], "invalid_logprob")
        self.assertIsNone(result["valid_response"])
        self.assertFalse(result["scorable_response"])
        self.assertTrue(any(v["logprob"].get("hex") == (1e-12).hex()
                            for v in result["numeric_evidence"]["class_logprobs"]))
        self.assertFalse(result["original_numeric_values_recovered"])
        self.client.chat.completions.create.assert_called_once()

    def test_lost_grant_commit_never_dispatches_or_replays(self):
        transaction = self.store.transaction
        def lose(changes):
            transaction(changes)
            if any(k.startswith("sufficiency-validation-grant:") for k, _, _ in changes):
                raise RuntimeError("lost grant")
        before = copy.deepcopy(self.store.storage.rows[self.attempt1])
        with patch.object(self.store, "transaction", side_effect=lose), self.assertRaises(RuntimeError):
            self.execute()
        self.client.chat.completions.create.assert_not_called()
        self.assertEqual(self.store.storage.rows[self.attempt1], before)
        self.assertEqual(self.store.storage.rows[self.opkey][0]["attempts"], 2)
        self.directory = self.root / "jobs/copied-sample"
        self.directory.mkdir()
        with self.assertRaisesRegex(ControlError, "Authority changed"):
            self.execute()
        self.client.chat.completions.create.assert_not_called()

    def test_conflicting_grant_cannot_dispatch(self):
        transaction = self.store.transaction
        before = copy.deepcopy(self.store.storage.rows[self.opkey])
        def conflict(changes):
            if any(k.startswith("sufficiency-validation-grant:") for k, _, _ in changes):
                raise ControlError("ETag conflict")
            transaction(changes)
        with patch.object(self.store, "transaction", side_effect=conflict), self.assertRaisesRegex(ControlError, "ETag"):
            self.execute()
        self.client.chat.completions.create.assert_not_called()
        self.assertEqual(before, self.store.storage.rows[self.opkey])

    def test_lost_diagnostic_commit_keeps_local_numeric_evidence_and_pending(self):
        transaction = self.store.transaction
        def lose(changes):
            transaction(changes)
            if any(k.startswith("sufficiency-validation-diagnostic:") for k, _, _ in changes):
                raise RuntimeError("lost result")
        with patch.object(self.store, "transaction", side_effect=lose), self.assertRaises(RuntimeError):
            self.execute()
        self.assertTrue((self.directory / "local-diagnostic.json").exists())
        self.assertFalse((self.directory / "diagnostic.json").exists())
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, self.name])

    def test_receipt_since_inspection_or_changed_root_blocks_sample(self):
        before = copy.deepcopy(self.store.storage.rows)
        receipt = shot.SufficiencyLedger._key(self.run, self.name + ":1", "receipt")
        self.store.transaction([(receipt, {"request_sha256": "late"}, None)])
        with self.assertRaisesRegex(ControlError, "snapshot changed"):
            self.execute()
        self.store.storage.rows = before
        self.store.storage.rows[ROOT][0]["sessions"] += 1
        self.directory = self.root / "jobs/changed-authority-sample"
        self.directory.mkdir()
        with self.assertRaisesRegex(ControlError, "Authority changed"):
            self.execute()
        self.client.chat.completions.create.assert_not_called()

    def test_late_receipt_after_grant_blocks_transport(self):
        original = shot.grant
        def late(ledger, review, report):
            value = original(ledger, review, report)
            self.store.transaction([(ledger._key(self.run, self.name + ":1", "receipt"),
                                     {"request_sha256": value["request_sha256"]}, None)])
            return value
        with patch.object(shot, "grant", side_effect=late):
            result = self.execute()
        self.assertEqual(result["model_requests"], 0)
        self.assertTrue(result["pending_retained"])
        self.client.chat.completions.create.assert_not_called()

    def test_numeric_persistence_failure_prevents_scoring(self):
        original = shot.exclusive_json
        def fail(path, value):
            if path.name == "numeric-response.json":
                raise OSError("private body")
            original(path, value)
        with patch.object(shot, "exclusive_json", side_effect=fail), patch("backend.positive_score") as score:
            result = self.execute()
        score.assert_not_called()
        self.assertEqual(result["reason"], "diagnostic_persistence_failed")
        self.assertNotIn("private body", str(result))
        self.client.chat.completions.create.assert_called_once()

    def test_http429_has_no_retry_even_when_original_evaluation_would_retry(self):
        error = self.evaluation.openai.APIStatusError()
        error.status_code = 429
        self.client.chat.completions.create.side_effect = error
        result = self.execute()
        self.assertEqual(result["http_status"], 429)
        self.assertEqual(result["model_requests"], 1)
        self.assertFalse(result["scorable_response"])
        self.client.chat.completions.create.assert_called_once()

    def test_changed_review_expiry_and_capacity_execution_are_rejected_offline(self):
        for mutation in (
            {"max_new_model_requests": 2}, {"storage_request_limit": 101}, {"target_attempt": 3},
            {"expires_at": "2000-01-01T00:00:00Z"}, {"expires_at": "2099-01-01T00:00:00Z"},
            {"remaining_credit_usd": "20"}, {"execution_approved": False},
            {"capacity_proposal": {**self.review["capacity_proposal"], "capacity_execution_approved": True}},
        ):
            with self.subTest(mutation=mutation), self.assertRaises((ControlError, ValueError)):
                shot.validate_review(self.root, {**self.review, **mutation})
        self.client.chat.completions.create.assert_not_called()

    def test_proposal_fits_retained_reserve_and_rejects_larger_unfunded_extension(self):
        data, _, report, _, _, _ = shot.inputs(self.root, self.inspection_path)
        data = list(copy.deepcopy(data))
        old = data[3]["storage"]
        old.update(max_requests=6650000, max_sessions=123, request_usd="0.00000044",
                   margin="1.25", bootstrap_usd="0.10", capacity_usd="0.20",
                   transfer_usd="1.00", reserve_usd="5.30")
        report = {**report, "remaining_capacity": {"requests": 2982840, "sessions": 41},
                  "baseline_remaining_schedule": {"requests": 3002920, "sessions": 43}}
        original = copy.deepcopy(data[3])
        proposal = shot.capacity_proposal(data, report)
        self.assertEqual(proposal["added_requests"], 20380)
        self.assertEqual(proposal["added_sessions"], 5)
        self.assertEqual(proposal["proposed_max_requests"], 6670380)
        self.assertEqual(proposal["proposed_max_sessions"], 128)
        self.assertEqual(shot.money(proposal["minimum_storage_reserve_usd"]), shot.money("5.293709"))
        self.assertFalse(proposal["capacity_execution_approved"])
        self.assertEqual(data[3], original)
        report["remaining_capacity"]["requests"] -= 20000
        with self.assertRaisesRegex(ControlError, "reserve does not cover"):
            shot.capacity_proposal(data, report)

    def test_expiring_token_after_grant_is_not_refreshed_and_sends_no_request(self):
        original = shot.grant
        token = self.evaluation.credential.__enter__.return_value.get_token.return_value
        def expire(ledger, review, report):
            value = original(ledger, review, report)
            token.expires_on = shot.time.time() + 100
            return value
        with patch.object(shot, "grant", side_effect=expire):
            result = self.execute()
        self.assertEqual(result["model_requests"], 0)
        self.evaluation.credential.__enter__.return_value.get_token.assert_called_once()
        self.client.chat.completions.create.assert_not_called()

    def test_cli_marker_blocks_reentry_and_never_chains(self):
        args = ["execute", "--root", str(self.root), "--review", str(self.path),
                "--execute-approved-pilot-sample"]
        self.store.budget = shot.inspection.InspectionBudget(100)
        with redirect_stdout(io.StringIO()):
            shot.main(args)
        with self.assertRaises(FileExistsError):
            shot.main(args)
        self.client.chat.completions.create.assert_called_once()
        self.assertFalse((self.root / "jobs/renew-pilot-capacity").exists())


if __name__ == "__main__":
    unittest.main()
