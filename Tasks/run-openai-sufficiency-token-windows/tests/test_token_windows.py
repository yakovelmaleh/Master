import copy
from pathlib import Path
import sys
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))
sys.path.insert(0, str(TASK.parent / "canonicalize-openai-sufficiency-scoring/tests"))
import token_windows as windows
import window_policy as policy
import test_canonical_activation as fixtures
from cloud_control import ControlError, ROOT, RequestBudget
from protocol import digest, file_hash, read_json, write_json


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.prior = fixtures.CanonicalTests()
        self.prior.setUp()
        self.addCleanup(self.prior.doCleanups)
        self.prior.activate()
        self.prior.install()
        self.root, self.store, self.client = self.prior.root, self.prior.store, self.prior.client
        self.batch, self.control = self.prior.batch, self.prior.prior.control
        old = windows.runtime.template(self.root, "canonical-validate", "token-failure", self.batch)
        self.prior.prior.approve_job(old["evaluation"])
        old["canonical_policy_approved"] = True
        self.old_path = self.root.parent / "token-failure.json"
        write_json(self.old_path, old)
        self.failed = self.root / "jobs/canonical-validate-token-failure"
        self.failed.mkdir()
        (self.failed / "submit.sbatch").write_text("#!/bin/sh\n")
        for name, value in (
            ("submission.json", {"job_id": "45678", "stage": "canonical-validate", "job_label": "token-failure",
                                 "canonical_approved": True, "status": "submitted",
                                 "study_sha256": old["evaluation"]["study_sha256"],
                                 "script_sha256": file_hash(self.failed / "submit.sbatch"),
                                 "canonical_review": {"review_path": str(self.old_path),
                                     "review_sha256": file_hash(self.old_path),
                                     "implementation_sha256": policy.scoring.implementation_hash()}}),
            ("worker.started", {"job_id": "45678"}),
            ("canonical.started", {"review_sha256": digest(old)}),
            ("runner-binding.started", {
                "review_sha256": digest(old), "runner_binding_sha256": policy.runner_binding.implementation_hash(),
                "original_runner_sha256": file_hash(policy.runner_binding.ORIGINAL)}),
        ):
            write_json(self.failed / name, value)
        authorized = windows.evaluation.runner.core.authorized
        def failure(*args, **kwargs):
            stop_after = 0 if self._testMethodName == "test_prediction_window_limit_preserves_logical_batch" else 1
            if self.client.chat.completions.create.call_count >= stop_after:
                raise ControlError("Prepared token missing or expiring; stop without refreshing.")
            return authorized(*args, **kwargs)
        self.store.budget = RequestBudget(old["storage_request_limit"])
        with patch.object(windows.evaluation.runner.core, "authorized", side_effect=failure):
            with self.assertRaisesRegex(ControlError, "Prepared token"):
                windows.runtime.execute(self.root, old, self.failed)
        self.assertIsNone(self.store.storage.rows[ROOT][0]["pending"])
        (self.failed / "slurm-45678.err").write_text(
            'File "inspection_auth.py", line 31, in get_token\n'
            "ControlError: Prepared token missing or expiring; stop without refreshing.\n")
        write_json(self.failed / "worker-status.json", {"job_id": "45678", "status": "failed", "error_type": "CalledProcessError"})
        write_json(self.failed / "failure.json", {"error_type": "ControlError", "cloud_access_may_have_occurred": True})
        self.store.credential.tokens = {scope: NS(token="DO-NOT-PRINT", expires_on=time.time() + 7200)
                                       for scope in ("https://management.azure.com/.default", "https://storage.azure.com/.default")}
        self.model_token = sys.modules["azure.identity"].AzureCliCredential.return_value.__enter__.return_value.get_token
        self.model_token.return_value = NS(token="DO-NOT-PRINT", expires_on=time.time() + 7200)
        self.review = self.approve(policy.template(self.root, policy.RENEW, failed_path=self.old_path))
        self.path = self.root.parent / "window-renewal.json"
        write_json(self.path, self.review)
        self.directory = self.root / "jobs" / policy.RENEW
        self.directory.mkdir()
        self.client.chat.completions.create.reset_mock()
        self.store.authenticate.reset_mock()

    def approve(self, value):
        value.update(remaining_credit_usd="100", expires_at="2100-01-04T00:00:00Z",
                     execution_approved=True, checks={k: True for k in policy.CHECKS})
        return value

    def renew(self):
        self.store.budget = RequestBudget(100)
        return windows.renew(self.root, self.review, self.directory)

    def install(self):
        (self.directory / "submit.sbatch").write_text("#!/bin/sh\n")
        for name, value in (
            ("worker-status.json", {"job_id": "45679", "status": "succeeded", "stage": policy.RENEW}),
            ("submission.json", {"job_id": "45679", "status": "submitted", "stage": policy.RENEW,
                                 "token_window_approved": True, "script_sha256": file_hash(self.directory / "submit.sbatch"),
                                 "token_window_review": {"review_path": str(self.path), "review_sha256": file_hash(self.path),
                                                         "implementation_sha256": policy.implementation_hash()}}),
            ("worker.started", {"job_id": "45679"}), ("token-window.started", {"review_sha256": digest(self.review)}),
        ):
            write_json(self.directory / name, value)
        return windows.install(self.root, self.path)

    def job(self, label, batch=None, stage="window-validate"):
        review = self.approve(policy.template(self.root, stage, label, batch or self.batch))
        directory = self.root / "jobs" / (stage + "-" + label)
        directory.mkdir()
        self.store.budget = RequestBudget(review["storage_request_limit"])
        result = windows.execute_window(self.root, review, directory)
        self.assertLessEqual(result["storage_requests_used"], review["storage_request_limit"])
        return result

    def test_renewal_retains_every_old_row_and_only_extends_sessions(self):
        before = copy.deepcopy(self.store.storage.rows)
        result = self.renew()
        self.assertEqual(result["model_requests"], 0)
        self.assertLessEqual(result["storage_requests_used"], 100)
        self.client.chat.completions.create.assert_not_called()
        for key, value in before.items():
            if key != ROOT:
                self.assertEqual(self.store.storage.rows[key], value)
        after = self.store.storage.rows[ROOT][0]
        for key in before[ROOT][0]:
            if key not in ("epoch", "sessions", "io_reserved", "storage"):
                self.assertEqual(after[key], before[ROOT][0][key])
        for key in before[ROOT][0]["storage"]:
            if key != "max_sessions":
                self.assertEqual(after["storage"][key], before[ROOT][0]["storage"][key])
        self.assertFalse((self.root / "token-window-policy.json").exists())
        self.install()
        result = self.job("resume")
        self.assertTrue(result["result"]["cell_complete"])
        self.assertEqual(result["model_requests"], 1)
        self.assertEqual(result["reused_predictions"], 3)
        self.client.chat.completions.create.assert_called_once()

    def test_token_pause_is_confirmed_and_resume_reuses_all_completed_rows(self):
        self.renew()
        self.install()
        wall = [time.time()]
        original_window = windows.TokenWindow
        def factory(tokens, expiries):
            return original_window(tokens, expiries, wall=lambda: wall[0])
        response = self.client.chat.completions.create.return_value
        def near_expiry(**kwargs):
            wall[0] = self.model_token.return_value.expires_on - 800
            return response
        with patch.object(windows, "TokenWindow", side_effect=factory):
            self.client.chat.completions.create.side_effect = near_expiry
            result = self.job("pause")
        self.assertTrue(result["result"]["paused"])
        self.assertFalse(result["result"]["cell_complete"])
        self.assertIsNone(self.store.storage.rows[ROOT][0]["pending"])
        self.client.chat.completions.create.side_effect = None
        self.client.chat.completions.create.reset_mock()
        result = self.job("finish")
        self.assertTrue(result["result"]["cell_complete"])
        self.assertEqual(result["model_requests"], 0)
        self.client.chat.completions.create.assert_not_called()

    def test_short_startup_tokens_do_not_acquire_lease_or_refresh(self):
        self.renew()
        self.install()
        self.model_token.return_value.expires_on = time.time() + 1700
        self.model_token.reset_mock()
        with patch.object(self.store, "acquire", wraps=self.store.acquire) as acquire:
            with self.assertRaisesRegex(ControlError, "before lease"):
                self.job("short")
            acquire.assert_not_called()
        self.model_token.assert_called_once()
        self.client.chat.completions.create.assert_not_called()

    def test_429_retry_pauses_only_after_confirmed_rejection_and_keeps_attempt_limit(self):
        self.renew()
        self.install()
        wall = [time.time()]
        original_window = windows.TokenWindow
        error = sys.modules["openai"].APIStatusError("private")
        error.status_code, error.response = 429, NS(headers={"retry-after": "0"})
        def rejected(**kwargs):
            wall[0] = self.model_token.return_value.expires_on - 500
            raise error
        self.client.chat.completions.create.side_effect = rejected
        with patch.object(windows, "TokenWindow", side_effect=lambda ts, es: original_window(ts, es, wall=lambda: wall[0])):
            result = self.job("rejected")
        self.assertTrue(result["result"]["paused"])
        self.assertEqual(result["model_requests"], 1)
        self.assertIsNone(self.store.storage.rows[ROOT][0]["pending"])
        self.client.chat.completions.create.side_effect = None
        result = self.job("accepted")
        self.assertTrue(result["result"]["cell_complete"])
        scores = read_json(self.root / "validation" / self.batch["cell"] / "scores.json")
        self.assertEqual(scores[-1]["attempts"], 2)

    def test_pending_or_mismatched_cache_never_resamples(self):
        self.renew()
        self.install()
        before = copy.deepcopy(self.store.storage.rows)
        run = self.prior.review["captured"]["run"]
        key = windows.WindowLedger._key(run, f"validation-{self.batch['cell']}-0")
        for mode in ("pending", "request", "unknown"):
            self.store.storage.rows = copy.deepcopy(before)
            if mode == "pending":
                self.store.storage.rows[ROOT][0]["pending"] = [run, "unknown"]
            elif mode == "request":
                self.store.storage.rows[key][0]["request_sha256"] = "changed"
            else:
                self.store.storage.rows[key][0]["status"] = "dispatched"
            with self.subTest(mode=mode), self.assertRaises(ControlError):
                self.job(mode)
        self.client.chat.completions.create.assert_not_called()

    def test_maximum_retries_fit_reviewed_per_prediction_transport(self):
        self.renew()
        self.install()
        error = sys.modules["openai"].APIStatusError("private")
        error.status_code, error.response = 429, NS(headers={"retry-after": "0"})
        self.client.chat.completions.create.side_effect = [error, error, self.prior.bad]
        call = windows.evaluation.runner.core.score_once
        costs = []
        def measured(*args, **kwargs):
            start = self.store.budget.used
            value = call(*args, **kwargs)
            costs.append(self.store.budget.used - start + 1)
            return value
        with patch.object(windows.evaluation.runner.core, "score_once", side_effect=measured):
            result = self.job("max-retries")
        self.assertEqual(result["model_requests"], 3)
        self.assertEqual(len(costs), 1)
        self.assertLessEqual(max(costs), 124)

    def test_expired_history_is_not_new_permission_and_reviews_are_pinned(self):
        old = read_json(self.old_path)
        old["evaluation"]["expires_at"] = "2099-01-01T00:00:00Z"
        write_json(self.old_path, old)
        plan = read_json(self.failed / "submission.json")
        plan["canonical_review"]["review_sha256"] = file_hash(self.old_path)
        write_json(self.failed / "submission.json", plan)
        write_json(self.failed / "canonical.started", {"review_sha256": digest(old)})
        marker = read_json(self.failed / "runner-binding.started")
        write_json(self.failed / "runner-binding.started", {**marker, "review_sha256": digest(old)})
        value = policy.template(self.root, policy.RENEW, failed_path=self.old_path)
        self.assertFalse(value["execution_approved"])
        with self.assertRaises(ControlError):
            policy.validate(self.root, value)
        for mutation in ({"execution_approved": False}, {"checks": {}}, {"expires_at": "2099-01-01T00:00:00Z"},
                         {"max_added_sessions": 9999}, {"storage_request_limit": 101}):
            with self.subTest(mutation=mutation), self.assertRaises(ControlError):
                policy.validate(self.root, {**self.review, **mutation})
        self.store.authenticate.assert_not_called()

    def test_capacity_and_credit_cannot_be_silently_increased(self):
        before = copy.deepcopy(self.store.storage.rows)
        for mode in ("requests", "credit"):
            self.store.storage.rows = copy.deepcopy(before)
            self.directory = self.root / "jobs" / ("capacity-" + mode)
            self.directory.mkdir()
            if mode == "requests":
                state = self.store.storage.rows[ROOT][0]
                state["io_reserved"] = state["storage"]["max_requests"] - 100
            else:
                self.review["remaining_credit_usd"] = "21"
            with self.subTest(mode=mode), self.assertRaises(ControlError):
                self.renew()
            self.assertEqual(self.store.storage.rows[ROOT][0]["total"], before[ROOT][0]["total"])

    def test_lost_renewal_commit_and_local_receipt_cannot_install_or_replay(self):
        before = copy.deepcopy(self.store.storage.rows)
        transaction, exclusive = self.store.transaction, windows.exclusive_json
        for mode in ("commit", "local"):
            self.store.storage.rows = copy.deepcopy(before)
            self.directory = self.root / "jobs" / ("lost-" + mode)
            self.directory.mkdir()
            def fail_commit(changes):
                transaction(changes)
                if mode == "commit" and any(k.startswith("sufficiency-token-windows:") for k, _, _ in changes):
                    raise RuntimeError("lost response")
            def fail_local(path, value):
                if mode == "local" and path.name == "local-result.json":
                    raise OSError("disk failure")
                exclusive(path, value)
            with patch.object(self.store, "transaction", side_effect=fail_commit), patch.object(
                windows, "exclusive_json", side_effect=fail_local
            ), self.subTest(mode=mode), self.assertRaises((RuntimeError, OSError)):
                self.renew()
            self.assertFalse((self.directory / "result.json").exists())
            with self.assertRaises((ControlError, FileExistsError)):
                self.renew()
        self.client.chat.completions.create.assert_not_called()

    def test_partial_install_is_local_only_and_retains_original(self):
        self.renew()
        self.install()
        old = read_json(self.directory / "previous-cloud-approval.json")
        write_json(self.control / "cloud-approval.json", old)
        self.store.authenticate.reset_mock()
        self.assertTrue(windows.install(self.root, self.path)["installed"])
        self.store.authenticate.assert_not_called()
        self.assertEqual(read_json(self.directory / "previous-cloud-approval.json"), old)
        write_json(self.root / "token-window-policy.json", {"changed": True})
        with self.assertRaises(ControlError):
            windows.install(self.root, self.path)

    def test_window_count_exhaustion_blocks_new_calls(self):
        self.renew()
        self.install()
        run = self.prior.review["captured"]["run"]
        key = windows.WindowLedger._key(run, digest(self.batch), "token-window-count")
        self.store.storage.rows[key] = ({"windows": policy.window_count(self.batch), "batch": self.batch}, "count")
        with self.assertRaisesRegex(ControlError, "window count exhausted"):
            self.job("exhausted")
        self.client.chat.completions.create.assert_not_called()

    def test_corrupted_counter_or_lost_ownership_never_confirms_a_pause(self):
        self.renew()
        self.install()
        before = copy.deepcopy(self.store.storage.rows)
        run = self.prior.review["captured"]["run"]
        key = windows.WindowLedger._key(run, digest(self.batch), "token-window-count")
        for index, count in enumerate(({"windows": True, "batch": self.batch},
                                       {"windows": 1, "batch": {**self.batch, "start": 1}})):
            self.store.storage.rows = copy.deepcopy(before)
            self.store.storage.rows[key] = (count, "count")
            with self.subTest(count=count), self.assertRaisesRegex(ControlError, "counter"):
                self.job("corrupt-" + str(index))
        self.store.storage.rows = copy.deepcopy(before)
        original = windows.evaluate_window
        def stale(*args):
            original(*args)
            self.store.storage.rows[ROOT][0]["epoch"] = "replacement-owner"
            raise windows.PauseWindow("token_or_runtime_window")
        with patch.object(windows, "evaluate_window", side_effect=stale), self.assertRaises(ControlError):
            self.job("stale")
        self.assertFalse((self.root / "jobs/window-validate-stale/local-result.json").exists())

    def test_prediction_window_limit_preserves_logical_batch(self):
        with patch.dict(policy.POLICY, {"max_predictions_per_window": 1}):
            self.review = self.approve(policy.template(self.root, policy.RENEW, failed_path=self.old_path))
            write_json(self.path, self.review)
            self.renew()
            self.install()
            first = self.job("one")
            self.assertTrue(first["result"]["paused"])
            self.assertEqual(first["model_requests"], 1)
            self.assertFalse((self.root / "batches/validation" / self.batch["cell"] / "0.json").exists())
            second = self.job("two")
            self.assertTrue(second["result"]["cell_complete"])
            self.assertEqual(second["model_requests"], 1)
            self.assertEqual(second["result"]["batch_rows"], 4)
            self.assertEqual(second["reused_predictions"], 3)

    def test_unknown_sdk_failure_is_not_a_successful_pause(self):
        self.renew()
        self.install()
        self.client.chat.completions.create.side_effect = TimeoutError("unknown")
        with self.assertRaises(TimeoutError):
            self.job("unknown")
        self.assertIsNotNone(self.store.storage.rows[ROOT][0]["pending"])
        self.assertFalse((self.root / "jobs/window-validate-unknown/result.json").exists())
        self.assertFalse((self.root / "jobs/window-validate-unknown/local-result.json").exists())

    def test_completed_batch_can_finish_cell_without_new_predictions(self):
        self.renew()
        self.install()
        import prompt_inference
        with patch.object(prompt_inference, "complete_cell", side_effect=OSError("local interruption")):
            with self.assertRaises(OSError):
                self.job("assembly")
        self.assertTrue((self.root / "batches/validation" / self.batch["cell"] / "0.json").exists())
        self.client.chat.completions.create.reset_mock()
        result = self.job("assemble-cached")
        self.assertTrue(result["result"]["cell_complete"])
        self.assertEqual(result["model_requests"], 0)
        self.client.chat.completions.create.assert_not_called()

    def test_full_lifecycle_preserves_scoring_and_final_test_seal(self):
        self.renew()
        self.install()
        self.job("pilot")
        data = windows.evaluation.inputs(self.root, "validate")
        full = self.root.parent / "full-approval.json"
        write_json(full, {**data[1], "scope": "full"})
        self.prior.job("preflight", "full", approval=full)
        test_batch = next(b for b in self.prior.batches if b["split"] == "test")
        with self.assertRaisesRegex(ValueError, "selection seal"):
            self.job("too-early", test_batch, "window-test")
        pilot = {previous_key for previous_key in (policy.previous.cell_key(*c) for c in policy.previous.PILOT)}
        for batch in self.prior.batches:
            if batch["split"] == "validation" and batch["cell"] not in pilot:
                self.job(batch["cell"], batch)
        self.prior.job("seal", "sealed")
        import test_sufficiency as scientific
        with patch("data_contract.load_project", side_effect=scientific.loader), patch(
            "data_contract.baseline_predictions", return_value=(scientific.np.asarray([.1, .9, .1, .9]), {"fixture": True})
        ):
            for batch in self.prior.batches:
                if batch["split"] == "test":
                    self.job(batch["cell"], batch, "window-test")
        write_json(self.prior.prior.prior.directory / "worker-status.json", {"status": "succeeded"})
        report = self.prior.job("report", "report")["result"]
        self.assertTrue(report["complete"])
        self.assertEqual(len(report["cells"]), 8)


class ClockTests(unittest.TestCase):
    def test_wall_clock_rollback_cannot_extend_a_window(self):
        wall, mono = [10000], [100]
        window = windows.TokenWindow([NS(expires_on=14000)], [], wall=lambda: wall[0], monotonic=lambda: mono[0])
        wall[0] -= 9000
        mono[0] += 2000
        with self.assertRaises(windows.PauseWindow):
            window.require(900)
        with self.assertRaises(ControlError):
            window.require(500, pause=False)


if __name__ == "__main__":
    unittest.main()
