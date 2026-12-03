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
import pilot_resolution as resolution
from cloud_control import ControlError, ROOT, RequestBudget
from protocol import digest, file_hash, read_json, write_json

spec = importlib.util.spec_from_file_location(
    "renewed_pilot_fixture", TASK.parent / "renew-openai-sufficiency-permissions/tests/test_renew_permissions.py")
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class PilotResolutionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RenewalTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.store = self.fixture.root, self.fixture.store
        renewal = resolution.renewal
        directory = self.fixture.directory
        script = directory / "submit.sbatch"
        script.write_text("#!/bin/sh\n")
        write_json(directory / "submission.json", {
            "status": "submitted", "stage": renewal.STAGE, "job_id": "25114322",
            "permission_renewal_approved": True, "script_sha256": file_hash(script),
            "permission_renewal_review": renewal.queued_review(self.root, self.fixture.review_path),
        })
        write_json(directory / "worker.started", {"job_id": "25114322"})
        write_json(directory / "renewal.started", {"review_sha256": digest(self.fixture.review)})
        self.fixture.execute()
        write_json(directory / "worker-status.json", {
            "status": "succeeded", "stage": renewal.STAGE, "job_id": "25114322",
            "model_calls": 0, "pending_retained": True, "local_approvals_installed": False,
            "authorizes_continuation": False,
        })
        renewal.install(self.root, self.fixture.review_path)
        for module in ("cloud_control", "cost_control", "renew_permissions", "pilot_resolution"):
            patcher = patch(module + ".datetime", wraps=datetime)
            clock = patcher.start()
            clock.now.return_value = datetime(2100, 1, 3, tzinfo=timezone.utc)
            self.addCleanup(patcher.stop)
        patcher = patch.object(resolution, "InspectionStore", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.review = resolution.template(self.root, self.fixture.review_path)
        self.review.update(remaining_credit_usd="100", expires_at="2100-01-04T00:00:00Z",
                           execution_approved=True, checks={k: True for k in resolution.CHECKS})
        self.path = self.root.parent / "pilot-resolution-approved.json"
        write_json(self.path, self.review)
        self.directory = self.root / "jobs" / resolution.STAGE
        self.directory.mkdir()
        self.run, self.name = self.review["captured"]["run"], self.review["captured"]["operation"]
        self.opkey = resolution.SufficiencyLedger._key(self.run, self.name)
        self.store.authenticate.reset_mock()
        self.fixture.fixture.client.reset_mock()
        self.fixture.fixture.evaluation.openai.OpenAI.reset_mock()

    def execute(self):
        self.store.budget = resolution.diagnostic.inspection.InspectionBudget(100)
        return resolution.execute(self.root, self.review, self.directory)

    def fresh_directory(self, name):
        self.directory = self.root / "jobs" / name
        self.directory.mkdir()

    def test_expired_historical_reviews_resolve_only_with_installed_fresh_permissions(self):
        with self.assertRaises(ControlError):
            resolution.renewal.unexpired(self.fixture.review["expires_at"])
        before = copy.deepcopy(self.store.storage.rows)
        old_files = {p: p.read_bytes() for p in self.fixture.directory.rglob("*") if p.is_file()}
        value = self.execute()
        after = self.store.storage.rows
        changed = {ROOT, self.opkey, resolution.SufficiencyLedger._key(self.run, self.name + ":2", "attempt")}
        for key in before:
            if key not in changed:
                self.assertEqual(before[key], after[key], key)
        for key in before[ROOT][0]:
            if key not in ("epoch", "io_reserved", "sessions", "pending"):
                self.assertEqual(before[ROOT][0][key], after[ROOT][0][key], key)
        self.assertEqual(before[ROOT][0]["io_reserved"] + 100, after[ROOT][0]["io_reserved"])
        self.assertEqual(before[ROOT][0]["sessions"] + 1, after[ROOT][0]["sessions"])
        self.assertIsNone(after[ROOT][0]["pending"])
        self.assertEqual(after[self.opkey][0]["reserved"], before[self.opkey][0]["reserved"])
        self.assertEqual(after[self.opkey][0]["status"], "succeeded")
        self.assertFalse(after[self.opkey][0]["actual_complete"])
        self.assertEqual(value["model_calls"], 0)
        self.assertFalse(value["authorizes_continuation"])
        self.assertTrue(value["study_response_accepted"])
        self.assertLessEqual(value["storage_requests_used"], 100)
        self.assertEqual(old_files, {p: p.read_bytes() for p in self.fixture.directory.rglob("*") if p.is_file()})
        self.fixture.fixture.client.chat.completions.create.assert_not_called()
        self.fixture.fixture.evaluation.openai.OpenAI.assert_not_called()
        data = resolution.validate_review(self.root, self.review)
        self.store.budget = resolution.diagnostic.inspection.InspectionBudget(100)
        ledger = resolution.SufficiencyLedger(self.store, data["binding"], data["storage"]["storage"],
                                              remaining_credit="100", access_expires=data["storage"]["expires_at"])
        ledger.bind(self.root, data["config"])
        with ledger.session(requests=lambda: 100):
            previous = before[self.opkey][0]
            saved = ledger.perform(self.run, self.name, previous["reserved"], previous["kind"],
                                   previous["request"], lambda: self.fail("must reuse cached response"), attempts=3)
            self.assertEqual(saved["resolution_review_sha256"], digest(self.review))
            self.assertEqual(saved["unresolved_attempts"], [1])
            with self.assertRaisesRegex(ControlError, "no matching receipt"):
                ledger.recover_receipt(self.run, self.name)

    def test_no_install_or_changed_backups_cannot_authorize_resolution(self):
        candidates = (
            self.fixture.directory / "installation.json",
            self.fixture.directory / "previous-authorization.json",
            self.root / "authorization.json",
            self.fixture.control / "cloud-approval.json",
            self.fixture.fixture.directory / "numeric-response.json",
        )
        for path in candidates:
            content = path.read_bytes()
            with self.subTest(path=path):
                write_json(path, {"changed": True})
                with self.assertRaises((ControlError, KeyError)):
                    resolution.validate_review(self.root, self.review)
                path.write_bytes(content)
        self.store.authenticate.assert_not_called()

    def test_false_checks_changed_policy_expiry_limits_and_credit_stop_offline(self):
        for mutation in (
            {"checks": {}}, {"policy": "choose-best"}, {"execution_approved": False},
            {"expires_at": "2099-01-01T00:00:00Z"}, {"expires_at": "2102-01-01T00:00:00Z"},
            {"storage_request_limit": 101}, {"model_calls": 1}, {"remaining_credit_usd": "20"},
            {"captured": {**self.review["captured"], "attempt": 3}},
        ):
            with self.subTest(mutation=mutation), self.assertRaises(ControlError):
                resolution.validate_review(self.root, {**self.review, **mutation})
        self.store.authenticate.assert_not_called()

    def test_stale_renewal_epoch_and_changed_cloud_evidence_stop_before_session(self):
        before = copy.deepcopy(self.store.storage.rows)
        data = resolution.validate_review(self.root, self.review)
        ledger = resolution.SufficiencyLedger(self.store, data["binding"], data["storage"]["storage"],
                                              remaining_credit="100")
        keys, _ = resolution.rows_at(ledger, data)
        for key in (ROOT, keys["permission_renewal"], keys["unresolved"], keys["diagnostic"]):
            self.fresh_directory("changed-" + str(len(list((self.root / "jobs").iterdir()))))
            self.store.storage.rows = copy.deepcopy(before)
            self.store.storage.rows[key][0]["epoch" if key == ROOT else "changed"] = "other"
            snapshot = copy.deepcopy(self.store.storage.rows)
            with self.subTest(key=key), self.assertRaises(ControlError):
                self.execute()
            self.assertEqual(snapshot, self.store.storage.rows)

    def test_late_receipt_race_is_fenced_atomically(self):
        transaction = self.store.transaction
        key = resolution.SufficiencyLedger._key(self.run, self.name + ":1", "receipt")
        before = copy.deepcopy(self.store.storage.rows[self.opkey])
        def race(changes):
            if any(k.startswith("sufficiency-validation-resolution:") for k, _, _ in changes):
                transaction([(key, {"late": True}, None)])
            transaction(changes)
        with patch.object(self.store, "transaction", side_effect=race), self.assertRaises(ControlError):
            self.execute()
        self.assertEqual(before, self.store.storage.rows[self.opkey])
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, self.name])
        self.assertEqual(self.store.storage.rows[key][0], {"late": True})

    def test_lost_commit_never_replays_or_reports_success(self):
        transaction = self.store.transaction
        def lose(changes):
            transaction(changes)
            if any(k.startswith("sufficiency-validation-resolution:") for k, _, _ in changes):
                raise RuntimeError("lost response")
        with patch.object(self.store, "transaction", side_effect=lose), self.assertRaises(RuntimeError):
            self.execute()
        self.assertFalse((self.directory / "resolution.json").exists())
        self.fresh_directory("copied-lost-job")
        with self.assertRaises(ControlError):
            self.execute()
        self.fixture.fixture.client.chat.completions.create.assert_not_called()

    def test_insufficient_full_capacity_or_credit_does_not_clear_pending(self):
        before = copy.deepcopy(self.store.storage.rows)
        for low_credit in (False, True):
            self.fresh_directory("insufficient-" + str(low_credit))
            self.store.storage.rows = copy.deepcopy(before)
            if low_credit:
                self.review["remaining_credit_usd"] = "21"
            else:
                state = self.store.storage.rows[ROOT][0]
                state["io_reserved"] = state["storage"]["max_requests"] - 100
            with self.subTest(low_credit=low_credit), self.assertRaises(ControlError):
                self.execute()
            self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, self.name])
            self.assertEqual(before[self.opkey], self.store.storage.rows[self.opkey])

    def test_stale_owner_before_final_write_cannot_clear_pending(self):
        real = resolution.resolve
        def steal(ledger, *args):
            self.store.storage.rows[ROOT][0]["epoch"] = "stale"
            return real(ledger, *args)
        with patch.object(resolution, "resolve", side_effect=steal), self.assertRaises(ControlError):
            self.execute()
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, self.name])

    def test_local_result_failure_remains_uncertain_and_cannot_replay(self):
        real = resolution.exclusive_json
        def fail(path, value):
            if path.name == "local-resolution.json":
                raise OSError("disk failure")
            real(path, value)
        with patch.object(resolution, "exclusive_json", side_effect=fail), self.assertRaises(OSError):
            self.execute()
        self.assertFalse((self.directory / "resolution.json").exists())
        self.fresh_directory("copied-local-failure")
        with self.assertRaises(ControlError):
            self.execute()

    def test_numeric_evaluation_reuses_recorded_row_and_processes_every_remaining_row(self):
        self.execute()
        import numeric_evaluation as numeric
        storage = read_json(self.fixture.control / "cloud-approval.json")
        with patch.object(numeric.evaluation, "access_at", return_value=storage):
            review = numeric.template(self.root, "after-resolution")
            review["evaluation"].update(
                remaining_credit_usd="100", expires_at="2100-01-04T00:00:00Z",
                execution_approved=True, checks={k: True for k in numeric.evaluation.CHECKS})
            review["numeric_capture_approved"] = True
            directory = self.root / "jobs/numeric-validate-after-resolution"
            directory.mkdir()
            self.store.budget = RequestBudget(review["evaluation"]["storage_request_limit"])
            result = numeric.execute(self.root, review, directory)
        self.assertEqual(result["model_requests"], 1)
        self.assertTrue(result["result"]["cell_complete"])
        rows = read_json(self.root / "batches/validation/Jira-20-text/0.json")
        self.assertEqual(len(rows), 4)
        accepted = rows[int(self.name.rsplit("-", 1)[1])]
        self.assertEqual(accepted["unresolved_attempts"], [1])
        self.assertEqual(accepted["resolution_review_sha256"], digest(self.review))

    def test_cli_marker_and_report_keep_prior_replacements_and_metrics(self):
        self.store.budget = resolution.diagnostic.inspection.InspectionBudget(100)
        args = ["resolve", "--root", str(self.root), "--review", str(self.path),
                "--execute-approved-pilot-resolution"]
        with redirect_stdout(io.StringIO()):
            resolution.main(args)
        with self.assertRaises(FileExistsError):
            resolution.main(args)
        write_json(self.directory / "worker-status.json", {"status": "succeeded"})
        report = {"limitations": ["original"], "validation_replacements": [{"earlier": True}],
                  "cells": [{"metric": 0.42}]}
        write_json(self.root / "llm_report.json", report)
        resolution.annotate_report(self.root)
        resolution.annotate_report(self.root)
        saved = read_json(self.root / "llm_report.json")
        self.assertEqual(saved["cells"], report["cells"])
        self.assertEqual(saved["validation_replacements"], report["validation_replacements"])
        self.assertEqual(len(saved["pilot_retry_replacements"]), 1)
        self.assertEqual(saved["pilot_retry_replacements"][0]["operation"], self.name)
        write_json(self.directory / "worker-status.json", {"status": "failed"})
        with self.assertRaises(ControlError):
            resolution.annotate_report(self.root)


if __name__ == "__main__":
    unittest.main()
