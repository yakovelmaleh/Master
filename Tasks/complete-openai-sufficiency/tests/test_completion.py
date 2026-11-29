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
import completion
from cloud_control import ControlError, ROOT, RequestBudget
from protocol import digest, read_json, write_json

spec = importlib.util.spec_from_file_location(
    "resolution_fixture", TASK.parent / "resolve-openai-sufficiency-validation/tests/test_validation_resolution.py",
)
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ResolutionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.execute()
        self.root, self.store = self.fixture.root, self.fixture.store
        self.evaluation = self.fixture.fixture.evaluation
        self.client = self.fixture.fixture.client
        self.run = self.fixture.run
        self.old = self.evaluation.storage
        patcher = patch.object(completion, "InspectionStore", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def review(self, stage, path=None):
        review = completion.template(self.root, stage, path)
        review.update(remaining_credit_usd="100", expires_at="2094-01-01T00:00:00Z",
                      execution_approved=True, checks={k: True for k in completion.CHECKS})
        return review

    def execute(self, review, suffix=""):
        directory = self.root / "jobs" / (review["stage"] + suffix)
        directory.mkdir()
        self.store.budget = RequestBudget(review["storage_request_limit"])
        return completion.execute(self.root, review, directory)

    def renew_and_install(self):
        value = self.execute(self.review("renew-sessions"))
        candidate = read_json(self.root / "jobs/renew-sessions/new-cloud-approval.json")
        patcher = patch.object(completion.evaluation, "access_at", return_value=candidate)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value, candidate

    def pilot_and_full_review(self):
        self.renew_and_install()
        self.evaluation.job("validate", "finish-text")
        self.evaluation.job("validate", "finish-structured")
        path = self.root.parent / "full-model-approved.json"
        write_json(path, self.evaluation.fixture.approval("full"))
        self.client.reset_mock()
        return self.review("remaining-preflight", path)

    def test_session_only_renewal_preserves_all_existing_rows_money_and_request_cap(self):
        before = copy.deepcopy(self.store.storage.rows)
        value = self.execute(self.review("renew-sessions"))
        after = self.store.storage.rows
        for key in before:
            if key != ROOT:
                self.assertEqual(before[key], after[key], key)
        for key in before[ROOT][0]:
            if key not in ("epoch", "sessions", "io_reserved", "storage"):
                self.assertEqual(before[ROOT][0][key], after[ROOT][0][key], key)
        old_storage, new_storage = before[ROOT][0]["storage"], after[ROOT][0]["storage"]
        self.assertEqual(new_storage, {**old_storage, "max_sessions": old_storage["max_sessions"] + 3})
        self.assertEqual(after[ROOT][0]["io_reserved"], before[ROOT][0]["io_reserved"] + 100)
        self.assertEqual(after[ROOT][0]["sessions"], before[ROOT][0]["sessions"] + 1)
        self.assertFalse(value["local_approval_installed"])
        self.assertFalse(value["authorizes_continuation"])
        self.assertLessEqual(value["storage_requests_used"], 100)
        self.client.chat.completions.create.assert_not_called()
        self.client.models.list.assert_not_called()
        self.assertEqual(self.evaluation.storage, self.old)

    def test_full_preflight_deducts_only_completed_pilot_and_smoke_without_refunding_counters(self):
        review = self.pilot_and_full_review()
        before = copy.deepcopy(self.store.storage.rows[ROOT][0])
        value = self.execute(review)
        proof = value["capacity_proof"]
        remaining = proof["remaining_envelope"]
        original = proof["original_envelope"]
        config = self.evaluation.config
        prepared = read_json(self.root / "prepared.json")
        self.assertEqual(remaining["sessions"], original["sessions"] - 3)
        self.assertEqual(remaining["requests"], original["requests"]
                         - completion.control_requests("smoke", prepared, config)
                         - 2 * completion.control_requests("validate", prepared, config))
        self.assertEqual(set(proof["verified_completed"]["pilot"]), {"Jira-20-text", "Jira-20-structured"})
        state = self.store.storage.rows[ROOT][0]
        self.assertEqual(state["io_reserved"], before["io_reserved"] + review["storage_request_limit"])
        self.assertEqual(state["sessions"], before["sessions"] + 1)
        self.assertEqual(state["quarantine"], before["quarantine"])
        self.assertEqual(read_json(self.root / "authorization.json")["approval"]["scope"], "full")
        self.client.chat.completions.create.assert_not_called()
        self.client.models.list.assert_called_once()
        self.assertFalse(value["authorizes_continuation"])
        self.assertLessEqual(value["storage_requests_used"], review["storage_request_limit"])

    def test_remaining_envelope_fits_when_original_double_counted_envelope_does_not(self):
        review = self.pilot_and_full_review()
        state = self.store.storage.rows[ROOT][0]
        prepared = read_json(self.root / "prepared.json")
        original = completion.estimate(prepared, self.evaluation.config,
                                       self.evaluation.fixture.approval("full"))["control_requests"]["full"]
        state["sessions"] = state["storage"]["max_sessions"] - (original["sessions"] - 3) - 1
        value = self.execute(review)
        remaining = value["capacity_proof"]["remaining_envelope"]
        after = self.store.storage.rows[ROOT][0]
        self.assertEqual(after["storage"]["max_sessions"] - after["sessions"], remaining["sessions"])
        self.assertLess(remaining["sessions"], original["sessions"])

    def test_missing_completed_batch_prevents_deduction_before_metadata_requests(self):
        review = self.pilot_and_full_review()
        key = completion.SufficiencyLedger._key(self.run, "batch-validation-Jira-20-text-0", "artifact")
        del self.store.storage.rows[key]
        with self.assertRaisesRegex(ControlError, "Missing pilot batch"):
            self.execute(review)
        self.client.models.list.assert_not_called()
        self.client.chat.completions.create.assert_not_called()

    def test_changed_pilot_cache_prevents_deduction(self):
        review = self.pilot_and_full_review()
        path = self.root / "batches/validation/Jira-20-text/0.json"
        value = read_json(path)
        value[0]["score"] = .12345
        write_json(path, value)
        with self.assertRaises(ValueError):
            self.execute(review)
        self.client.models.list.assert_not_called()

    def test_no_full_preflight_before_pilot_completion(self):
        self.renew_and_install()
        path = self.root.parent / "full-model-approved.json"
        write_json(path, self.evaluation.fixture.approval("full"))
        with self.assertRaises(FileNotFoundError):
            self.execute(self.review("remaining-preflight", path))
        self.client.models.list.assert_not_called()

    def test_renewal_changed_epoch_and_lost_commit_never_replay(self):
        review = self.review("renew-sessions")
        transaction = self.store.transaction
        def lost(changes):
            transaction(changes)
            if any(k.startswith("sufficiency-storage-renewal:") for k, _, _ in changes):
                raise RuntimeError("lost renewal response")
        with patch.object(self.store, "transaction", side_effect=lost), self.assertRaises(RuntimeError):
            self.execute(review)
        self.assertFalse((self.root / "jobs/renew-sessions/result.json").exists())
        with self.assertRaises(ControlError):
            self.execute(review, "-replay")
        self.client.chat.completions.create.assert_not_called()

    def test_review_cannot_increase_requests_money_or_sessions_beyond_exact_policy(self):
        review = self.review("renew-sessions")
        for key, value in (("added_sessions", 4), ("request_cap_unchanged", 99999999),
                           ("storage_reserve_unchanged_usd", "6"), ("total_cap_unchanged_usd", 101),
                           ("remaining_credit_usd", "20"), ("expires_at", "2000-01-01T00:00:00Z")):
            with self.subTest(key=key), self.assertRaises(ControlError):
                completion.validate_review(self.root, {**review, key: value})

    def test_insufficient_remaining_capacity_still_blocks_authorization(self):
        review = self.pilot_and_full_review()
        state = self.store.storage.rows[ROOT][0]
        state["sessions"] = state["storage"]["max_sessions"] - 1
        with self.assertRaisesRegex(ControlError, "complete scope"):
            self.execute(review)
        self.client.models.list.assert_not_called()
        self.assertEqual(read_json(self.root / "authorization.json")["approval"]["scope"], "pilot")

    def test_full_preflight_lost_claim_and_replay_never_repeat_metadata(self):
        review = self.pilot_and_full_review()
        transaction = self.store.transaction
        def lost(changes):
            transaction(changes)
            if any(k.startswith("sufficiency-evaluation-job:") for k, _, _ in changes):
                raise RuntimeError("lost job claim")
        with patch.object(self.store, "transaction", side_effect=lost), self.assertRaises(RuntimeError):
            self.execute(review)
        self.client.models.list.assert_not_called()
        with self.assertRaisesRegex(ControlError, "already consumed"):
            self.execute(review, "-replay")
        self.client.models.list.assert_not_called()

    def test_session_renewal_rejects_new_work_since_resolution(self):
        state, etag = self.store.get(ROOT)
        self.store.transaction([(ROOT, {**state, "epoch": "another-worker"}, etag)])
        with self.assertRaisesRegex(ControlError, "Authority changed"):
            self.execute(self.review("renew-sessions"))
        self.assertEqual(self.store.storage.rows[ROOT][0]["storage"], self.old["storage"])

    def test_cli_templates_offline_and_execution_cannot_reenter(self):
        output = self.root.parent / "completion-template.json"
        with redirect_stdout(io.StringIO()):
            completion.main(["template", "--root", str(self.root), "--stage", "renew-sessions", "--output", str(output)])
        self.assertFalse(any(read_json(output)["checks"].values()))
        approved = self.root.parent / "completion-approved.json"
        write_json(approved, self.review("renew-sessions"))
        args = ["execute", "--root", str(self.root), "--review", str(approved)]
        with patch.object(completion, "execute") as execute, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                completion.main(args)
            execute.assert_not_called()
            execute.side_effect = RuntimeError("uncertain")
            with self.assertRaises(RuntimeError):
                completion.main([*args, "--execute-approved-completion"])
            with self.assertRaises(FileExistsError):
                completion.main([*args, "--execute-approved-completion"])
            execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
