import copy
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
import renew_permissions as renewal
from cloud_control import ControlError, ROOT
from protocol import digest, file_hash, read_json, write_json

spec = importlib.util.spec_from_file_location(
    "renewal_diagnostic_fixture",
    TASK.parent / "diagnose-openai-sufficiency-pilot-retry/tests/test_pilot_diagnostic.py",
)
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class RenewalTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PilotDiagnosticTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.path = self.fixture.path
        directory = self.fixture.directory
        script = directory / "submit.sbatch"
        script.write_text("#!/bin/sh\n")
        write_json(directory / "submission.json", {
            "status": "submitted", "job_id": "24648157", "stage": renewal.diagnostic.STAGE,
            "pilot_sample_approved": True, "script_sha256": file_hash(script),
            "pilot_sample_review": renewal.diagnostic.queued_review(self.root, self.path),
        })
        write_json(directory / "worker.started", {"job_id": "24648157"})
        write_json(directory / "diagnostic.started", {"review_sha256": digest(self.fixture.review)})
        self.fixture.execute()
        write_json(directory / "worker-status.json", {
            "status": "succeeded", "job_id": "24648157", "stage": renewal.diagnostic.STAGE,
            "model_requests": 1, "scorable_response": True, "pending_retained": True,
            "study_response_accepted": False, "authorizes_continuation": False,
        })
        self.control = self.root.parent / "control"
        self.control.mkdir()
        write_json(self.control / "cloud-approval.json", self.fixture.evaluation.storage)
        for patcher in (
            patch.object(renewal, "CONTROL", self.control),
            patch.object(renewal, "binding_at", return_value=fixtures.fixtures.fixtures.fixtures.BINDING),
            patch.object(renewal, "InspectionStore", return_value=self.store),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        for module in ("cloud_control", "cost_control", "renew_permissions"):
            patcher = patch(module + ".datetime", wraps=datetime)
            clock = patcher.start()
            clock.now.return_value = datetime(2100, 1, 1, tzinfo=timezone.utc)
            self.addCleanup(patcher.stop)
        self.review = renewal.template(self.root, self.path, "2101-01-01T00:00:00Z")
        self.review.update(remaining_credit_usd="100", expires_at="2100-01-02T00:00:00Z",
                           execution_approved=True, checks={k: True for k in renewal.CHECKS})
        self.review_path = self.root.parent / "renewal-approved.json"
        write_json(self.review_path, self.review)
        self.directory = self.root / "jobs" / renewal.STAGE
        self.directory.mkdir()
        self.fixture.client.reset_mock()
        self.fixture.evaluation.openai.OpenAI.reset_mock()
        self.store.authenticate.reset_mock()

    def execute(self):
        self.store.budget = renewal.diagnostic.inspection.InspectionBudget(100)
        return renewal.execute(self.root, self.review, self.directory)

    def successful(self):
        value = self.execute()
        write_json(self.directory / "worker-status.json", {"status": "succeeded"})
        return value

    def test_expired_permissions_are_evidence_and_fresh_renewal_preserves_pending_and_money(self):
        with self.assertRaises((ControlError, ValueError)):
            renewal.diagnostic.validate_review(self.root, self.fixture.review)
        before = copy.deepcopy(self.store.storage.rows)
        old_files = {self.root / "authorization.json": (self.root / "authorization.json").read_bytes(),
                     self.control / "cloud-approval.json": (self.control / "cloud-approval.json").read_bytes()}
        value = self.execute()
        after = self.store.storage.rows
        allocation_key = "run:" + self.fixture.run
        for key in before:
            if key not in (ROOT, allocation_key):
                self.assertEqual(before[key], after[key], key)
        for key in before[ROOT][0]:
            if key not in ("storage", "epoch", "io_reserved", "sessions"):
                self.assertEqual(before[ROOT][0][key], after[ROOT][0][key], key)
        for key in before[allocation_key][0]:
            if key not in ("approval", "authorization"):
                self.assertEqual(before[allocation_key][0][key], after[allocation_key][0][key], key)
        old_model = before[allocation_key][0]["approval"]
        self.assertEqual(after[allocation_key][0]["approval"], {
            **old_model, "expires_at": self.review["requested_expires_at"], "remaining_credit_usd": "100",
        })
        self.assertEqual(after[ROOT][0]["io_reserved"], before[ROOT][0]["io_reserved"] + 100)
        self.assertEqual(after[ROOT][0]["sessions"], before[ROOT][0]["sessions"] + 1)
        self.assertEqual(value["model_calls"], 0)
        self.assertTrue(value["pending_retained"])
        self.assertFalse(value["local_approvals_installed"])
        self.assertFalse(value["study_response_accepted"])
        self.assertLessEqual(value["storage_requests_used"], 100)
        for path, content in old_files.items():
            self.assertEqual(path.read_bytes(), content)
        self.fixture.client.chat.completions.create.assert_not_called()
        self.fixture.evaluation.openai.OpenAI.assert_not_called()

    def test_deadline_scope_credit_and_false_checks_are_not_bypasses(self):
        for mutation in (
            {"expires_at": "2099-01-01T00:00:00Z"}, {"execution_approved": False},
            {"max_requests": self.review["max_requests"] + 1}, {"model_calls": 1},
            {"storage_request_limit": 101}, {"total_cap_usd": 200}, {"checks": {}},
            {"storage_reserve_usd": "6"},
        ):
            with self.subTest(mutation=mutation), self.assertRaises((ControlError, ValueError)):
                renewal.validate_review(self.root, {**self.review, **mutation})
        self.review["remaining_credit_usd"] = "20"
        with self.assertRaises(ValueError):
            renewal.validate_review(self.root, self.review)
        self.store.authenticate.assert_not_called()

    def test_changed_authority_epoch_stops_without_mutation(self):
        self.store.storage.rows[ROOT][0]["epoch"] = "new-owner"
        before = copy.deepcopy(self.store.storage.rows)
        with self.assertRaisesRegex(ControlError, "Authority differs"):
            self.execute()
        self.assertEqual(before, self.store.storage.rows)

    def test_late_receipt_prevents_renewal_without_consuming_receipt(self):
        key = renewal.SufficiencyLedger._key(self.fixture.run, self.fixture.name + ":1", "receipt")
        self.store.transaction([(key, {"late": True}, None)])
        before = copy.deepcopy(self.store.storage.rows)
        with self.assertRaisesRegex(ControlError, "Authority differs"):
            self.execute()
        self.assertEqual(before, self.store.storage.rows)

    def test_conflict_does_not_partially_renew_any_permission(self):
        transaction = self.store.transaction
        before = copy.deepcopy(self.store.storage.rows)
        def conflict(changes):
            if any(k.startswith("sufficiency-permission-renewal:") for k, _, _ in changes):
                raise ControlError("ETag conflict")
            transaction(changes)
        with patch.object(self.store, "transaction", side_effect=conflict), self.assertRaisesRegex(ControlError, "ETag"):
            self.execute()
        self.assertEqual(before, self.store.storage.rows)
        self.assertFalse((self.directory / "result.json").exists())

    def test_lost_commit_never_installs_or_replays(self):
        transaction = self.store.transaction
        def lost(changes):
            transaction(changes)
            if any(k.startswith("sufficiency-permission-renewal:") for k, _, _ in changes):
                raise RuntimeError("lost response")
        old_auth = (self.root / "authorization.json").read_bytes()
        with patch.object(self.store, "transaction", side_effect=lost), self.assertRaises(RuntimeError):
            self.execute()
        self.assertEqual(old_auth, (self.root / "authorization.json").read_bytes())
        with self.assertRaises(FileNotFoundError):
            renewal.install(self.root, self.review_path)
        self.directory = self.root / "jobs/copied-renewal"
        self.directory.mkdir()
        with self.assertRaises(ControlError):
            self.execute()

    def test_lease_timeout_stops_before_transaction(self):
        before = copy.deepcopy(self.store.storage.rows)
        with patch.object(renewal.time, "monotonic", side_effect=[0, 41]), self.assertRaisesRegex(ControlError, "deadline"):
            self.execute()
        self.assertEqual(before, self.store.storage.rows)

    def test_expanded_deadline_does_not_waive_retention_cost_review(self):
        self.review["checks"]["capacity_and_transfer_allowances_cover_extended_retention"] = False
        with self.assertRaises(ControlError):
            renewal.validate_review(self.root, self.review)
        data = renewal.historical(self.root, self.path)
        modified = copy.deepcopy(self.review)
        modified["max_requests"] = 10**12
        _, storage = renewal.candidates(data, modified)
        with self.assertRaises(ControlError):
            renewal.validate_storage(storage, data[1], self.root)

    def test_confirmed_local_install_keeps_exact_backups_and_makes_no_cloud_calls(self):
        self.successful()
        self.store.authenticate.reset_mock()
        original = (self.directory / "previous-authorization.json").read_bytes()
        value = renewal.install(self.root, self.review_path)
        self.assertTrue(value["local_approvals_installed"])
        self.assertFalse(value["cloud_access"])
        self.assertEqual((self.root / "authorization.json").read_bytes(),
                         (self.directory / "new-authorization.json").read_bytes())
        self.assertEqual((self.directory / "previous-authorization.json").read_bytes(), original)
        self.assertEqual(value, renewal.install(self.root, self.review_path))
        self.store.authenticate.assert_not_called()

    def test_partial_install_can_resume_only_exact_confirmed_candidates(self):
        self.successful()
        real_replace = renewal.os.replace
        def fail_model(source, target):
            if target == self.root / "authorization.json":
                raise OSError("interrupted")
            real_replace(source, target)
        with patch.object(renewal.os, "replace", side_effect=fail_model), self.assertRaises(OSError):
            renewal.install(self.root, self.review_path)
        self.assertEqual((self.control / "cloud-approval.json").read_bytes(),
                         (self.directory / "new-cloud-approval.json").read_bytes())
        self.assertEqual((self.root / "authorization.json").read_bytes(),
                         (self.directory / "previous-authorization.json").read_bytes())
        renewal.install(self.root, self.review_path)
        self.assertFalse(list(self.control.glob("*.tmp")))
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_install_refuses_changed_current_file_and_missing_worker_success(self):
        self.successful()
        write_json(self.directory / "worker-status.json", {"status": "failed"})
        with self.assertRaises(ControlError):
            renewal.install(self.root, self.review_path)
        write_json(self.directory / "worker-status.json", {"status": "succeeded"})
        path = self.control / "cloud-approval.json"
        changed = {**read_json(path), "changed": True}
        write_json(path, changed)
        with self.assertRaisesRegex(ControlError, "Local approval changed"):
            renewal.install(self.root, self.review_path)
        self.assertEqual(read_json(path), changed)


if __name__ == "__main__":
    unittest.main()
