import copy
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
import validation_resolution as resolution
from cloud_control import ControlError, ROOT
from protocol import digest, file_hash, read_json, write_json

spec = importlib.util.spec_from_file_location(
    "validation_diagnostic_fixture",
    TASK.parent / "diagnose-openai-sufficiency-validation/tests/test_validation_diagnostic.py",
)
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.DiagnosticTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.store = self.fixture.root, self.fixture.store
        self.original = self.fixture.review
        self.original_path = self.root.parent / "validation-diagnostic-approved.json"
        write_json(self.original_path, self.original)
        job = self.fixture.directory
        script = job / "submit.sbatch"
        script.write_text("#!/bin/sh\n")
        write_json(job / "submission.json", {
            "status": "submitted", "job_id": "24577431", "stage": resolution.diagnostic.STAGE,
            "validation_diagnostic_approved": True, "script_sha256": file_hash(script),
            "validation_diagnostic_review": resolution.diagnostic.queued_review(self.root, self.original_path),
        })
        write_json(job / "worker.started", {"job_id": "24577431"})
        with redirect_stdout(io.StringIO()):
            resolution.diagnostic.main(["diagnose", "--root", str(self.root), "--review", str(self.original_path),
                                        "--execute-approved-validation-diagnostic"])
        write_json(job / "worker-status.json", {
            "status": "succeeded", "job_id": "24577431", "diagnostic_recorded": True,
            "scorable_response": True, "model_requests": 1, "pending_retained": True,
            "study_response_accepted": False, "authorizes_continuation": False,
        })
        self.review = resolution.template(self.root, self.original_path)
        self.review.update(remaining_credit_usd="100", expires_at="2095-01-01T00:00:00Z",
                           execution_approved=True, checks={k: True for k in resolution.CHECKS})
        self.path = self.root.parent / "validation-resolution-approved.json"
        write_json(self.path, self.review)
        self.directory = self.root / "jobs" / resolution.STAGE
        self.directory.mkdir()
        self.fixture.fixture.reset_budget()
        self.fixture.client.chat.completions.create.reset_mock()
        self.fixture.sdk.OpenAI.reset_mock()
        constructor = patch.object(resolution, "InspectionStore", return_value=self.store)
        constructor.start()
        self.addCleanup(constructor.stop)
        self.run, self.name, self.opkey = self.fixture.run, self.fixture.name, self.fixture.opkey

    def execute(self):
        return resolution.execute(self.root, self.review, self.directory)

    def test_atomic_acceptance_keeps_original_and_money_and_reuses_score_without_call(self):
        before = copy.deepcopy(self.store.storage.rows)
        old_files = {p: p.read_bytes() for p in self.fixture.directory.rglob("*") if p.is_file()}
        result = self.execute()
        after = self.store.storage.rows
        changed = {ROOT, self.opkey, resolution.SufficiencyLedger._key(self.run, self.name + ":2", "attempt")}
        for key in before:
            if key not in changed:
                self.assertEqual(before[key], after[key], key)
        for key in before[ROOT][0]:
            if key not in ("epoch", "sessions", "io_reserved", "pending"):
                self.assertEqual(before[ROOT][0][key], after[ROOT][0][key], key)
        self.assertEqual(before[ROOT][0]["io_reserved"] + 100, after[ROOT][0]["io_reserved"])
        self.assertEqual(before[ROOT][0]["sessions"] + 1, after[ROOT][0]["sessions"])
        self.assertIsNone(after[ROOT][0]["pending"])
        self.assertEqual(after[self.opkey][0]["status"], "succeeded")
        self.assertEqual(after[self.opkey][0]["reserved"], before[self.opkey][0]["reserved"])
        self.assertFalse(after[self.opkey][0]["actual_complete"])
        self.assertEqual(after[self.opkey][0]["result"]["unresolved_attempts"], [1])
        self.assertEqual(result["model_calls"], 0)
        self.assertFalse(result["authorizes_continuation"])
        self.assertLessEqual(result["storage_requests_used"], 100)
        self.assertEqual(old_files, {p: p.read_bytes() for p in self.fixture.directory.rglob("*") if p.is_file()})
        self.fixture.client.chat.completions.create.assert_not_called()
        self.fixture.sdk.OpenAI.assert_not_called()
        self.fixture.fixture.reset_budget()
        config, approval, binding, storage = resolution.validate_review(self.root, self.review)[1][:4]
        ledger = resolution.SufficiencyLedger(self.store, binding, storage["storage"],
                                              remaining_credit="100", access_expires=storage["expires_at"])
        ledger.bind(self.root, config)
        with ledger.session(requests=lambda: 100):
            with patch.object(ledger, "dispatch", side_effect=AssertionError("must reuse saved result")):
                previous = before[self.opkey][0]
                saved = ledger.perform(self.run, self.name, previous["reserved"], previous["kind"],
                                       previous["request"], lambda: self.fail("model must not run"), attempts=3)
                self.assertEqual(saved, after[self.opkey][0]["result"])
            with self.assertRaisesRegex(ControlError, "no matching receipt"):
                ledger.recover_receipt(self.run, self.name)

    def test_numeric_recheck_rejects_corruption_and_never_accepts_invalid_response(self):
        value = read_json(self.fixture.directory / "diagnostic.json")
        for mutation in ("score", "hex", "label", "refused", "positive"):
            with self.subTest(mutation=mutation):
                wrong = copy.deepcopy(value)
                if mutation == "score":
                    wrong["valid_response"]["score"] = 0
                elif mutation == "hex":
                    wrong["numeric_evidence"]["class_logprobs"][0]["logprob"]["hex"] = "-0x1p+0"
                elif mutation == "label":
                    wrong["numeric_evidence"]["output_label"] = "0"
                elif mutation == "refused":
                    wrong["numeric_evidence"]["refused"] = True
                else:
                    wrong["numeric_evidence"]["class_logprobs"][0]["logprob"] = resolution.diagnostic.numeric.numeric_value(1e-12)
                with self.assertRaises((ControlError, ValueError)):
                    resolution.verify_numeric(wrong, self.fixture.config["model"])
        self.fixture.sdk.OpenAI.assert_not_called()

    def test_existing_evaluation_resumes_remaining_rows_and_keeps_replacement_provenance(self):
        self.execute()
        value = self.fixture.evaluation.job("validate", "after-resolution")
        self.assertEqual(value["model_requests"], 2)
        self.assertEqual(value["result"]["batch_rows"], 4)
        self.assertTrue(value["result"]["cell_complete"])
        rows = read_json(self.root / "batches/validation/Jira-20-text/0.json")
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1]["unresolved_attempts"], [1])
        self.assertEqual(rows[1]["resolution_review_sha256"], digest(self.review))
        records, _ = resolution.diagnostic.inspection.evaluation.runner.partition(
            self.root, "Jira-20-text", "validation",
        )
        self.assertEqual(
            [call.kwargs["messages"] for call in self.fixture.client.chat.completions.create.call_args_list],
            [record["messages"] for record in records[2:]],
        )

    def test_local_job_evidence_and_review_are_exact(self):
        for key, value in (("model_requests", 1), ("storage_request_limit", 101),
                           ("remaining_credit_usd", "20"), ("expires_at", "2000-01-01T00:00:00Z")):
            with self.subTest(key=key), self.assertRaises(ControlError):
                resolution.validate_review(self.root, {**self.review, key: value})
        path = self.fixture.directory / "worker.started"
        write_json(path, {"job_id": "other"})
        with self.assertRaises(ControlError):
            resolution.validate_review(self.root, self.review)

    def test_late_receipt_before_session_blocks_resolution(self):
        key = resolution.SufficiencyLedger._key(self.run, self.name + ":1", "receipt")
        self.store.transaction([(key, {"request_sha256": "late"}, None)])
        self.fixture.fixture.reset_budget()
        with self.assertRaisesRegex(ControlError, "receipt conflicts"):
            self.execute()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["status"], "dispatched")

    def test_receipt_racing_final_commit_is_rejected_atomically(self):
        transaction = self.store.transaction
        key = resolution.SufficiencyLedger._key(self.run, self.name + ":1", "receipt")
        def race(changes):
            if any(k.startswith("sufficiency-validation-resolution:") for k, _, _ in changes):
                transaction([(key, {"request_sha256": "late"}, None)])
            return transaction(changes)
        with patch.object(self.store, "transaction", side_effect=race), self.assertRaises(Exception):
            self.execute()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["status"], "dispatched")
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, self.name])
        self.assertFalse(any(k.startswith("sufficiency-validation-resolution:") for k in self.store.storage.rows))

    def test_lost_resolution_commit_has_no_local_success_and_cannot_replay(self):
        transaction = self.store.transaction
        def lost(changes):
            transaction(changes)
            if any(k.startswith("sufficiency-validation-resolution:") for k, _, _ in changes):
                raise RuntimeError("lost response")
        with patch.object(self.store, "transaction", side_effect=lost), self.assertRaises(RuntimeError):
            self.execute()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["status"], "succeeded")
        self.assertFalse((self.directory / "resolution.json").exists())
        self.fixture.fixture.reset_budget()
        other = self.root / "jobs/replay"
        other.mkdir()
        with self.assertRaisesRegex(ControlError, "Authority changed"):
            resolution.execute(self.root, self.review, other)
        self.fixture.sdk.OpenAI.assert_not_called()

    def test_stale_epoch_before_commit_prevents_resolution(self):
        original = resolution.resolve
        def stale(ledger, *args):
            state, etag = self.store.get(ROOT)
            self.store.transaction([(ROOT, {**state, "epoch": "different-owner"}, etag)])
            return original(ledger, *args)
        with patch.object(resolution, "resolve", side_effect=stale), self.assertRaisesRegex(ControlError, "ownership"):
            self.execute()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["status"], "dispatched")

    def test_current_credit_and_recorded_usage_gates(self):
        self.review["remaining_credit_usd"] = "21"
        with self.assertRaisesRegex(ControlError, "credit"):
            self.execute()
        value = read_json(self.fixture.directory / "diagnostic.json")
        value["valid_response"]["usage"]["input_tokens"] = 10**9
        data = resolution.diagnostic.validate_review(self.root, self.original)[0]
        with self.assertRaisesRegex(ControlError, "usage exceeds"):
            resolution.accounting(self.original, value, data[1])
        self.assertEqual(self.store.storage.rows[self.opkey][0]["status"], "dispatched")

    def test_capacity_check_uses_remaining_capacity_and_never_authorizes_full_scope(self):
        state = copy.deepcopy(self.store.storage.rows[ROOT][0])
        allocation = self.store.storage.rows["run:" + self.run][0]
        result = resolution.capacity(state, allocation, self.fixture.config, self.review, resolution.money("100"))
        self.assertFalse(result["scope_approved"])
        self.assertFalse(result["authorizes_continuation"])
        state["io_reserved"] = state["storage"]["max_requests"]
        state["sessions"] = state["storage"]["max_sessions"]
        result = resolution.capacity(state, allocation, self.fixture.config, self.review, resolution.money("20"))
        self.assertFalse(result["full_financial_bound_fits"])
        self.assertFalse(result["full_storage_envelope_fits"])
        self.assertEqual(result["requests_remaining"], 0)

    def test_report_annotation_is_idempotent_without_changing_metrics(self):
        self.execute()
        write_json(self.root / "llm_report.json", {"limitations": [], "cells": [{"metric": .5}]})
        resolution.annotate_report(self.root)
        first = read_json(self.root / "llm_report.json")
        resolution.annotate_report(self.root)
        self.assertEqual(first, read_json(self.root / "llm_report.json"))
        self.assertEqual(first["cells"], [{"metric": .5}])
        self.assertEqual(first["validation_replacements"][0]["unresolved_attempts"], [1])
        self.assertEqual(len(first["limitations"]), 1)

    def test_lost_session_commit_does_not_accept_response(self):
        transaction = self.store.transaction
        def lost(changes):
            transaction(changes)
            if len(changes) == 1 and changes[0][0] == ROOT:
                raise RuntimeError("lost session response")
        with patch.object(self.store, "transaction", side_effect=lost), self.assertRaises(RuntimeError):
            self.execute()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["status"], "dispatched")
        self.assertEqual(self.store.storage.rows[ROOT][0]["pending"], [self.run, self.name])
        self.fixture.sdk.OpenAI.assert_not_called()

    def test_authentication_failure_is_prelease_and_sanitized(self):
        with patch.object(self.store, "authenticate", side_effect=RuntimeError("PRIVATE")), patch.object(
            self.store, "acquire"
        ) as acquire, self.assertRaises(RuntimeError):
            self.execute()
        acquire.assert_not_called()
        saved = read_json(self.directory / "authentication.json")
        self.assertFalse(saved["authenticated"])
        self.assertNotIn("PRIVATE", str(saved))

    def test_local_write_failure_after_commit_never_claims_confirmed_success(self):
        save = resolution.exclusive_json
        def failed(path, value):
            if path.name == "local-resolution.json":
                raise OSError("disk full")
            save(path, value)
        with patch.object(resolution, "exclusive_json", side_effect=failed), self.assertRaises(OSError):
            self.execute()
        self.assertEqual(self.store.storage.rows[self.opkey][0]["status"], "succeeded")
        self.assertFalse((self.directory / "resolution.json").exists())
        write_json(self.root / "llm_report.json", {"limitations": [], "cells": []})
        with self.assertRaises(FileNotFoundError):
            resolution.annotate_report(self.root)

    def test_private_template_cli_consent_and_one_use_marker(self):
        output = self.root.parent / "resolution-template.json"
        with redirect_stdout(io.StringIO()):
            resolution.main(["template", "--root", str(self.root), "--diagnostic-review",
                             str(self.original_path), "--output", str(output)])
        self.assertFalse(any(read_json(output)["checks"].values()))
        self.fixture.sdk.OpenAI.assert_not_called()
        args = ["resolve", "--root", str(self.root), "--review", str(self.path)]
        with patch.object(resolution, "execute") as execute, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                resolution.main(args)
            execute.assert_not_called()
            execute.side_effect = RuntimeError("uncertain")
            with self.assertRaises(RuntimeError):
                resolution.main([*args, "--execute-approved-validation-resolution"])
            with self.assertRaises(FileExistsError):
                resolution.main([*args, "--execute-approved-validation-resolution"])
            execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
