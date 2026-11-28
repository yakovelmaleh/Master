import copy
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
sys.path.insert(0, str(TASK.parent / "run-openai-sufficiency-evaluation/tests"))
import inspect_validation as inspection
import test_evaluation as fixtures
from cloud_control import ControlError, ROOT, RequestBudget
from protocol import digest, file_hash, read_json, write_json


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EvaluationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.old_review = self.fixture.approved("validate", "pilot-01")
        self.old_path = self.root.parent / "evaluation-approved.json"
        write_json(self.old_path, self.old_review)
        self.failed = self.root / "jobs/eval-validate-pilot-01"
        self.failed.mkdir(parents=True)
        script = self.failed / "submit.sbatch"
        script.write_text("#!/bin/sh\n")
        write_json(self.failed / "submission.json", {
            "schema": "openai-sufficiency-cluster-job-v1", "cloud_access": True,
            "job_id": "24544473", "stage": "eval-validate", "job_label": "pilot-01",
            "status": "submitted", "evaluation_approved": True,
            "study_sha256": self.old_review["study_sha256"], "script_sha256": file_hash(script),
            "evaluation_review": inspection.evaluation.queued_review(self.root, self.old_path, "validate", "pilot-01"),
        })
        write_json(self.failed / "worker.started", {"job_id": "24544473"})
        valid = self.fixture.client.chat.completions.create.return_value
        invalid = copy.deepcopy(valid)
        for item in invalid.choices[0].logprobs.content[0].top_logprobs:
            if item.token == "0":
                item.logprob = 1e-12
        self.fixture.client.chat.completions.create.side_effect = [valid, invalid]
        self.store.budget = RequestBudget(self.old_review["storage_request_limit"])
        with self.assertRaises(ValueError):
            inspection.evaluation.main(["execute", "--root", str(self.root), "--review", str(self.old_path),
                                        "--execute-approved-evaluation"])
        write_json(self.failed / "worker-status.json", {
            "status": "failed", "job_id": "24544473", "cloud_access": True, "error_type": "CalledProcessError",
        })
        self.review = inspection.template(self.root, self.old_path)
        self.review.update(remaining_credit_usd="100", expires_at="2097-01-01T00:00:00Z",
                           execution_approved=True, checks={key: True for key in inspection.CHECKS})
        self.review_path = self.root.parent / "inspection-approved.json"
        write_json(self.review_path, self.review)
        self.reset_budget()
        self.fixture.openai.OpenAI.reset_mock()
        self.fixture.client.chat.completions.create.reset_mock()
        self.run = self.review["context"]["run"]
        self.opkey = inspection.SufficiencyLedger._key(self.run, inspection.OPERATIONS[1])
        self.receiptkey = inspection.SufficiencyLedger._key(self.run, inspection.OPERATIONS[1] + ":1", "receipt")

    def reset_budget(self):
        self.store.budget = inspection.InspectionBudget(100)

    def inspect(self):
        return inspection.inspect(self.root, self.review, self.store)

    def test_snapshot_of_real_failed_fixture_only_changes_session_bookkeeping(self):
        before = copy.deepcopy(self.store.storage.rows)
        local = {path: path.read_bytes() for path in self.failed.rglob("*") if path.is_file()}
        result = self.inspect()
        after = self.store.storage.rows
        self.assertEqual(set(before), set(after))
        for key in before:
            if key != ROOT:
                self.assertEqual(before[key], after[key])
        for key in before[ROOT][0]:
            if key not in ("epoch", "sessions", "io_reserved"):
                self.assertEqual(before[ROOT][0][key], after[ROOT][0][key], key)
        self.assertEqual(after[ROOT][0]["sessions"], before[ROOT][0]["sessions"] + 1)
        self.assertEqual(after[ROOT][0]["io_reserved"], before[ROOT][0]["io_reserved"] + 100)
        self.assertTrue(result["pending_matches_failure"])
        self.assertTrue(result["preceding_operation_succeeded"])
        self.assertFalse(result["failed_receipt_present"])
        self.assertFalse(result["authorizes_continuation"])
        self.assertFalse(result["actual_complete"])
        self.assertEqual(result["failed_outcome"], "UNRESOLVED")
        self.assertEqual(result["model_calls"], 0)
        self.assertLessEqual(result["inspection_requests_used"], 100)
        self.assertEqual(result["inspection_requests_used"], self.store.budget.used)
        self.assertEqual(local, {path: path.read_bytes() for path in self.failed.rglob("*") if path.is_file()})
        self.fixture.openai.OpenAI.assert_not_called()
        self.fixture.client.chat.completions.create.assert_not_called()

    def test_receipt_is_reported_not_adopted_or_exported(self):
        self.store.transaction([(self.receiptkey, {
            "request_sha256": self.review["context"]["request_sha256"][inspection.OPERATIONS[1]],
            "result": {"PRIVATE": "raw result"}, "actual": ".001",
        }, None)])
        self.reset_budget()
        before = copy.deepcopy(self.store.storage.rows[self.opkey])
        result = self.inspect()
        self.assertTrue(result["failed_receipt_present"])
        self.assertEqual(self.store.storage.rows[self.opkey], before)
        self.assertNotIn("PRIVATE", str(result))

    def test_offline_review_binds_files_original_approval_requests_and_limits(self):
        draft = inspection.template(self.root, self.old_path)
        self.assertFalse(draft["execution_approved"])
        self.assertFalse(any(draft["checks"].values()))
        original = (self.failed / "failure-diagnostic.json").read_bytes()
        write_json(self.failed / "failure-diagnostic.json", {"phase": "sdk"})
        with self.assertRaises(ControlError):
            inspection.validate_review(self.root, self.review)
        (self.failed / "failure-diagnostic.json").write_bytes(original)
        for field, value in (("storage_request_limit", 101), ("model_calls", 1),
                             ("expires_at", "2000-01-01T00:00:00Z"), ("remaining_credit_usd", "20")):
            with self.subTest(field=field), self.assertRaises(ControlError):
                inspection.validate_review(self.root, {**self.review, field: value})
        path = self.failed / "responses" / (inspection.OPERATIONS[1] + "-1.json")
        response = read_json(path)
        write_json(path, {**response, "request_sha256": "wrong"})
        with self.assertRaises(ControlError):
            inspection.template(self.root, self.old_path)

    def test_template_cli_is_private_offline_and_refuses_overwrite_or_in_run_output(self):
        output = self.root.parent / "inspection-template.json"
        args = ["template", "--root", str(self.root), "--evaluation-review", str(self.old_path)]
        before = copy.deepcopy(self.store.storage.rows)
        with patch.object(inspection, "InspectionStore") as constructor, redirect_stdout(io.StringIO()):
            inspection.main([*args, "--output", str(output)])
            with self.assertRaises(FileExistsError):
                inspection.main([*args, "--output", str(output)])
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                inspection.main([*args, "--output", str(self.root / "wrong.json")])
            constructor.assert_not_called()
        self.assertFalse(read_json(output)["execution_approved"])
        self.assertFalse(any(read_json(output)["checks"].values()))
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.storage.rows, before)
        self.fixture.openai.OpenAI.assert_not_called()

    def test_changed_pending_grant_attempt_allocation_or_prior_completion_stops(self):
        keys = [
            (ROOT, {"pending": None}),
            (inspection.SufficiencyLedger._key(self.run, "validate:pilot-01", "sufficiency-evaluation-job"),
             {"epoch": "different"}),
            (inspection.SufficiencyLedger._key(self.run, inspection.OPERATIONS[1] + ":1", "attempt"),
             {"status": "succeeded"}),
            ("run:" + self.run, {"scope": "full"}),
            (inspection.SufficiencyLedger._key(self.run, inspection.OPERATIONS[0]), {"result": None}),
            (self.receiptkey, {"request_sha256": "different"}),
        ]
        for key, change in keys:
            with self.subTest(key=key):
                original = copy.deepcopy(self.store.storage.rows)
                value, etag = self.store.get(key)
                self.store.transaction([(key, {**(value or {}), **change}, etag)])
                self.reset_budget()
                with self.assertRaises(ControlError):
                    self.inspect()
                self.assertEqual(self.store.storage.rows[self.opkey], original[self.opkey])
                self.store.storage.rows = original
                self.reset_budget()

    def test_late_receipt_and_owner_takeover_invalidate_snapshot(self):
        get, reads = self.store.get, {}
        def late(key):
            reads[key] = reads.get(key, 0) + 1
            if key == self.receiptkey and reads[key] == 2:
                self.store.transaction([(key, {
                    "request_sha256": self.review["context"]["request_sha256"][inspection.OPERATIONS[1]],
                }, None)])
            return get(key)
        with patch.object(self.store, "get", side_effect=late), self.assertRaisesRegex(ControlError, "Snapshot changed"):
            self.inspect()
        self.reset_budget()
        reads.clear()
        def takeover(key):
            reads[key] = reads.get(key, 0) + 1
            if key == ROOT and reads[key] == 2:
                state, etag = get(key)
                self.store.transaction([(key, {**state, "epoch": "other-owner"}, etag)])
            return get(key)
        with patch.object(self.store, "get", side_effect=takeover), self.assertRaisesRegex(ControlError, "ownership"):
            self.inspect()
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, inspection.OPERATIONS[1]])

    def test_lost_session_commit_keeps_pending_and_reservations(self):
        before = copy.deepcopy(self.store.storage.rows)
        def lost_reply():
            raise RuntimeError("lost commit response")
        self.store.storage.after_commit = lost_reply
        with self.assertRaises(RuntimeError):
            self.inspect()
        self.assertEqual(self.store.storage.rows[ROOT][0]["io_reserved"], before[ROOT][0]["io_reserved"] + 100)
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], before[ROOT][0]["pending"])
        self.assertEqual(self.store.storage.rows[self.opkey], before[self.opkey])

    def test_insufficient_credit_capacity_and_hard_request_cap_stop(self):
        self.review["remaining_credit_usd"] = "21"
        before = copy.deepcopy(self.store.storage.rows)
        with self.assertRaises(ControlError):
            self.inspect()
        self.assertEqual(self.store.storage.rows, before)
        self.review["remaining_credit_usd"] = "100"
        self.store.storage.rows[ROOT][0]["sessions"] = self.fixture.storage["storage"]["max_sessions"]
        self.reset_budget()
        with self.assertRaises(ControlError):
            self.inspect()
        self.store.budget.limit = 100000
        self.assertEqual(self.store.budget.limit, 100)
        self.reset_budget()
        self.store.budget.charge(100)
        with self.assertRaises(ControlError):
            self.store.budget.charge()

    def test_cli_requires_distinct_consent_and_authenticates_before_lease(self):
        args = ["execute", "--root", str(self.root), "--review", str(self.review_path)]
        with patch.object(inspection, "InspectionStore") as constructor, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                inspection.main(args)
            constructor.assert_not_called()
        events, acquire = [], self.store.acquire
        with patch.object(inspection, "InspectionStore", return_value=self.store), patch.object(
            self.store, "authenticate", side_effect=lambda: events.append("tokens")
        ), patch.object(self.store, "acquire", side_effect=lambda: events.append("lease") or acquire()), redirect_stdout(
            io.StringIO()
        ):
            inspection.main([*args, "--execute-approved-validation-inspection"])
            with self.assertRaises(FileExistsError):
                inspection.main([*args, "--execute-approved-validation-inspection"])
        self.assertEqual(events, ["tokens", "lease"])
        result = read_json(self.root / "jobs" / inspection.STAGE / "inspection.json")
        self.assertEqual(result["model_calls"], 0)
        self.assertFalse(result["authorizes_continuation"])

    def test_auth_failure_preserves_marker_and_does_not_touch_cloud_state(self):
        before = copy.deepcopy(self.store.storage.rows)
        args = ["execute", "--root", str(self.root), "--review", str(self.review_path),
                "--execute-approved-validation-inspection"]
        with patch.object(inspection, "InspectionStore", return_value=self.store) as constructor, patch.object(
            self.store, "authenticate", side_effect=RuntimeError("PRIVATE")
        ):
            with self.assertRaises(RuntimeError):
                inspection.main(args)
            with self.assertRaises(FileExistsError):
                inspection.main(args)
            constructor.assert_called_once()
        self.assertEqual(self.store.storage.rows, before)
        auth = read_json(self.root / "jobs" / inspection.STAGE / "authentication.json")
        self.assertFalse(auth["authenticated"])
        self.assertNotIn("PRIVATE", str(auth))

    def test_changed_local_evidence_or_lost_lease_cannot_publish_snapshot(self):
        get = self.store.get
        def change(key):
            if key == self.receiptkey:
                write_json(self.failed / "failure.json", {"error_type": "changed"})
            return get(key)
        with patch.object(self.store, "get", side_effect=change), self.assertRaises(ControlError):
            self.inspect()
        write_json(self.failed / "failure.json", {
            "error_type": "ValueError", "cloud_access_may_have_occurred": True,
        })
        self.reset_budget()
        with patch.object(self.store, "renew", side_effect=RuntimeError("lease lost")), self.assertRaises(
            ControlError
        ):
            self.inspect()
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, inspection.OPERATIONS[1]])

    def test_report_write_failure_preserves_original_records_and_blocks_reentry(self):
        original_write = inspection.exclusive_json
        def fail(path, value):
            if path.name == "inspection.json":
                raise OSError("PRIVATE")
            return original_write(path, value)
        args = ["execute", "--root", str(self.root), "--review", str(self.review_path),
                "--execute-approved-validation-inspection"]
        before = copy.deepcopy(self.store.storage.rows[self.opkey])
        with patch.object(inspection, "InspectionStore", return_value=self.store), patch.object(
            inspection, "exclusive_json", side_effect=fail
        ):
            with self.assertRaises(OSError):
                inspection.main(args)
            with self.assertRaises(FileExistsError):
                inspection.main(args)
        self.assertEqual(self.store.storage.rows[self.opkey], before)
        self.assertFalse((self.root / "jobs" / inspection.STAGE / "inspection.json").exists())


if __name__ == "__main__":
    unittest.main()
