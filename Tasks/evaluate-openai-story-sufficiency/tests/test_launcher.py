from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

TASK = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sufficiency_launcher", TASK / "cluster/submit_jobs.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.storage = Path(temporary.name).resolve()
        self.study = {"config": {"max_input_tokens": 10240}, "fixture": True}
        for mock in (
            patch.object(launcher, "signature", return_value=self.study),
            patch.object(launcher.Path, "home", return_value=self.storage),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.args = ["--storage", str(self.storage)]
        self.directory = self.storage / "openai-sufficiency-runs/openai-sufficiency-04/jobs/prepare"
        self.manifest = self.directory / "submission.json"

    def submit(self):
        with patch.object(launcher.subprocess, "check_output", side_effect=["", "123;cluster\n"]) as calls:
            with redirect_stdout(io.StringIO()):
                launcher.main(self.args)
        self.assertEqual([call.args[0][0] for call in calls.call_args_list], ["squeue", "sbatch"])
        return launcher.read_json(self.manifest)

    def test_amendment_stages_require_distinct_consent_and_do_not_chain(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "amendment-approved.json"
        approved = {"storage_request_limit": 100}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": launcher.file_hash(path),
                  "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "amend-scoring", "--amendment-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-pilot-resolution"],
                          ["--execute-approved-amendment", "--job-label", "again"]):
                with self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher.amend_scoring, "queued_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "909"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-amendment"])
        directory = root / "jobs/amend-scoring"
        def completed(command, check):
            self.assertEqual(command[2:4], [str(launcher.AMENDMENT_TASK / "amend_scoring.py"), "execute"])
            self.assertIn("--execute-approved-amendment", command)
            value = {"schema": "sufficiency-amendment-result-v1", "stage": "amend-scoring",
                     "review_sha256": launcher.digest(approved), "model_calls": 0,
                     "authorizes_continuation": False}
            launcher.write_json(directory / "local-result.json", value)
            launcher.write_json(directory / "result.json", {**value, "storage_requests_used": 50})
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "909"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher.amend_scoring, "queued_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued amendment"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher.amend_scoring, "queued_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertFalse(launcher.read_json(directory / "worker-status.json")["authorizes_continuation"])

    def test_token_windows_have_distinct_consent_labels_pins_and_no_chaining(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        for stage in launcher.token_windows.policy.STAGES:
            renewal = stage == launcher.token_windows.policy.RENEW
            label = [] if renewal else ["--job-label", "window-01"]
            path = self.storage / (stage + ".json")
            approved = {"storage_request_limit": 100, "max_model_requests": 0 if renewal else 288}
            launcher.write_json(path, approved)
            review = {"review_path": str(path), "review_sha256": launcher.file_hash(path),
                      "implementation_sha256": "fixture"}
            args = [*self.args, "--stage", stage, "--token-window-review", str(path), *label]
            with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
                for extra in ([], ["--execute-approved-canonical"]):
                    with self.assertRaises(SystemExit):
                        launcher.main([*args, *extra])
                with self.assertRaises(SystemExit):
                    launcher.main([*self.args, "--stage", stage, "--token-window-review", str(path),
                                   "--execute-approved-token-window", *([] if not renewal else ["--job-label", "bad"])])
                with self.assertRaises(SystemExit):
                    launcher.main(["--stage", "canonical-validate", "--token-window-review", str(path),
                                   "--execute-approved-token-window"])
                commands.assert_not_called()
            with patch.object(launcher.token_windows, "queued_review", return_value=review), patch.object(
                launcher.subprocess, "check_output", side_effect=["", "912"]
            ), redirect_stdout(io.StringIO()):
                launcher.main([*args, "--execute-approved-token-window"])
            directory = root / "jobs" / (stage + ("" if renewal else "-window-01"))
            def completed(command, check):
                self.assertEqual(command[2:4], [str(launcher.TOKEN_WINDOW_TASK / "token_windows.py"), "execute"])
                self.assertIn("--execute-approved-token-window", command)
                value = {"schema": "sufficiency-token-window-renewal-result-v1" if renewal else "sufficiency-token-window-result-v1",
                         "stage": stage, "review_sha256": launcher.digest(approved), "model_requests": 0,
                         "authorizes_continuation": False, "historical_reservations_released": False}
                if not renewal:
                    value["result"] = {"paused": True, "batch_complete": False, "cell_complete": False}
                launcher.write_json(directory / "local-result.json", value)
                launcher.write_json(directory / "result.json", {**value, "storage_requests_used": 50})
            with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "912"}), patch.object(
                launcher.subprocess, "run", side_effect=completed
            ) as run, redirect_stdout(io.StringIO()):
                with patch.object(launcher.token_windows, "queued_review", return_value={**review, "changed": True}):
                    with self.assertRaisesRegex(ValueError, "Queued token-window"):
                        launcher.run_job(directory / "submission.json")
                    run.assert_not_called()
                with patch.object(launcher.token_windows, "queued_review", return_value=review):
                    launcher.run_job(directory / "submission.json")
                    with self.assertRaises(FileExistsError):
                        launcher.run_job(directory / "submission.json")
                run.assert_called_once()
            status = launcher.read_json(directory / "worker-status.json")
            self.assertEqual(status["paused"], not renewal)
            self.assertFalse(status["authorizes_continuation"])

    def test_amended_batch_requires_label_and_its_own_review(self):
        with redirect_stderr(io.StringIO()), patch.object(launcher, "submit") as submit:
            for extra in ([], ["--amendment-review", "/private/review"],
                          ["--amendment-review", "/private/review", "--execute-approved-amendment"]):
                with self.assertRaises(SystemExit):
                    launcher.main(["--stage", "amended-validate", *extra])
            submit.assert_not_called()
            launcher.main(["--stage", "amended-validate", "--amendment-review", "/private/review",
                           "--execute-approved-amendment", "--job-label", "one-batch"])
            submit.assert_called_once()

    def test_canonical_activation_requires_distinct_consent_and_no_chaining(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "canonical-approved.json"
        approved = {"storage_request_limit": 100}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": launcher.file_hash(path),
                  "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "canonicalize-scoring", "--canonical-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-amendment"],
                          ["--execute-approved-canonical", "--job-label", "again"]):
                with self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher.canonical_scoring, "queued_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "910"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-canonical"])
        directory = root / "jobs/canonicalize-scoring"
        def completed(command, check):
            self.assertEqual(command[2:4], [str(launcher.CANONICAL_TASK / "canonical_scoring.py"), "execute"])
            self.assertIn("--execute-approved-canonical", command)
            value = {"schema": "sufficiency-canonical-activation-result-v2", "stage": "canonicalize-scoring",
                     "review_sha256": launcher.digest(approved), "model_calls": 0,
                     "authorizes_continuation": False}
            launcher.write_json(directory / "local-result.json", value)
            launcher.write_json(directory / "result.json", {**value, "storage_requests_used": 50})
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "910"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher.canonical_scoring, "queued_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued canonical"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher.canonical_scoring, "queued_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertFalse(launcher.read_json(directory / "worker-status.json")["authorizes_continuation"])

    def test_canonical_jobs_require_review_and_label_and_reject_cross_consent(self):
        with redirect_stderr(io.StringIO()), patch.object(launcher, "submit") as submit:
            for stage in launcher.canonical_scoring.runtime.STAGES:
                for extra in ([], ["--canonical-review", "/private/review"],
                              ["--canonical-review", "/private/review", "--execute-approved-canonical"]):
                    with self.assertRaises(SystemExit):
                        launcher.main(["--stage", stage, *extra])
                submit.assert_not_called()
            with self.assertRaises(SystemExit):
                launcher.main(["--stage", "amended-validate", "--canonical-review", "/private/review",
                               "--execute-approved-canonical", "--job-label", "one-batch"])
            launcher.main(["--stage", "canonical-validate", "--canonical-review", "/private/review",
                           "--execute-approved-canonical", "--job-label", "one-batch"])
            submit.assert_called_once()

    def test_cached_completion_requires_separate_consent_pins_review_and_never_chains(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "cached-approved.json"
        stage = launcher.cached_completion.STAGE
        approved = {"storage_request_limit": 100, "batch": {"cell": "Jira-20-text"}, "cell_result": {"threshold": .5}}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": launcher.file_hash(path),
                  "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", stage, "--cached-completion-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-canonical"],
                          ["--execute-approved-cached-completion", "--job-label", "again"]):
                with self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            with self.assertRaises(SystemExit):
                launcher.main(["--stage", "canonical-validate", "--cached-completion-review", str(path),
                               "--execute-approved-cached-completion", "--job-label", "again"])
            commands.assert_not_called()
        with patch.object(launcher.cached_completion, "queued_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "911"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-cached-completion"])
        directory = root / "jobs" / stage
        def completed(command, check):
            self.assertEqual(command[2:4], [str(launcher.CACHED_COMPLETION_TASK / "cached_completion.py"), "execute"])
            self.assertIn("--execute-approved-completion", command)
            value = {"schema": "sufficiency-cached-validation-result-v1", "stage": stage,
                     "review_sha256": launcher.digest(approved), "model_calls": 0,
                     "batch": approved["batch"], "cell_result": approved["cell_result"],
                     "authorizes_continuation": False}
            launcher.write_json(directory / "local-result.json", value)
            launcher.write_json(directory / "result.json", {**value, "storage_requests_used": 50})
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "911"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher.cached_completion, "queued_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued cached-completion"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher.cached_completion, "queued_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertFalse(launcher.read_json(directory / "worker-status.json")["authorizes_continuation"])

    def test_canonical_scientific_worker_pins_and_requires_explicit_runner_binding(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "canonical-batch-approved.json"
        approved = {"storage_request_limit": 100, "max_model_requests": 3}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": launcher.file_hash(path),
                  "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "canonical-validate", "--canonical-review", str(path),
                "--execute-approved-canonical", "--job-label", "bound"]
        with patch.object(launcher.canonical_scoring, "queued_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "912"]
        ), redirect_stdout(io.StringIO()):
            launcher.main(args)
        directory = root / "jobs/canonical-validate-bound"
        plan = launcher.read_json(directory / "submission.json")
        self.assertEqual(plan["canonical_review"], review)
        self.assertEqual(plan["runner_binding_sha256"], launcher.runner_binding.implementation_hash())
        def completed(command, check):
            self.assertEqual(command[2:4], [str(launcher.CACHED_COMPLETION_TASK / "bound_scoring.py"), "execute"])
            self.assertEqual(command[-2:], ["--runner-binding-sha256", plan["runner_binding_sha256"]])
            value = {"schema": "sufficiency-canonical-job-result-v2", "stage": "canonical-validate",
                     "review_sha256": launcher.digest(approved), "model_requests": 1,
                     "authorizes_continuation": False}
            launcher.write_json(directory / "local-result.json", value)
            launcher.write_json(directory / "result.json", {**value, "storage_requests_used": 50})
            launcher.write_json(directory / "runner-binding.started", {
                "review_sha256": launcher.digest(approved), "runner_binding_sha256": plan["runner_binding_sha256"],
                "original_runner_sha256": launcher.file_hash(launcher.runner_binding.ORIGINAL)})
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "912"}), patch.object(
            launcher.canonical_scoring, "queued_review", return_value=review
        ), patch.object(launcher.subprocess, "run", side_effect=completed) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher.runner_binding, "implementation_hash", return_value="changed"):
                with self.assertRaisesRegex(ValueError, "Queued runner binding"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            launcher.run_job(directory / "submission.json")
            with self.assertRaises(FileExistsError):
                launcher.run_job(directory / "submission.json")
            run.assert_called_once()

    def pilot_resolution_submission(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "pilot-resolution-approved.json"
        approved = {"captured": {"attempt": 2}, "diagnostic_sha256": "diagnostic", "accounting": {"retained": True}}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": launcher.file_hash(path), "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", launcher.pilot_resolution.STAGE, "--pilot-resolution-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-permission-renewal"], ["--execute-approved-validation-resolution"],
                          ["--execute-approved-pilot-resolution", "--job-label", "again"]):
                with self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher.pilot_resolution, "queued_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "908"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-pilot-resolution"])
        return root / "jobs" / launcher.pilot_resolution.STAGE, approved, review

    def test_pilot_resolution_has_distinct_consent_snapshot_binding_and_no_chaining(self):
        directory, approved, review = self.pilot_resolution_submission()
        def completed(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [str(launcher.PILOT_RESOLUTION_TASK / "pilot_resolution.py"), "resolve"])
            self.assertIn("--execute-approved-pilot-resolution", command)
            result = {
                **approved, "schema": "sufficiency-renewed-pilot-resolution-v1", "stage": launcher.pilot_resolution.STAGE,
                "review_sha256": launcher.digest(approved), "model_calls": 0, "resolved": True, "breached": False,
                "pending_retained": False, "study_response_accepted": True,
                "authorizes_continuation": False, "full_scope_check": {},
            }
            launcher.write_json(directory / "local-resolution.json", result)
            launcher.write_json(directory / "resolution.json", {**result, "storage_requests_used": 50})
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "908"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher.pilot_resolution, "queued_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued pilot resolution"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher.pilot_resolution, "queued_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertFalse(launcher.read_json(directory / "worker-status.json")["authorizes_continuation"])

    def test_pilot_resolution_rejects_unconfirmed_result_without_continuation(self):
        directory, approved, review = self.pilot_resolution_submission()
        def malformed(*args, **kwargs):
            launcher.write_json(directory / "resolution.json", {
                "schema": "sufficiency-renewed-pilot-resolution-v1", "stage": launcher.pilot_resolution.STAGE,
                "review_sha256": launcher.digest(approved), "model_calls": 1,
            })
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "908"}), patch.object(
            launcher.pilot_resolution, "queued_review", return_value=review
        ), patch.object(launcher.subprocess, "run", side_effect=malformed) as run:
            with self.assertRaisesRegex(ValueError, "confirmed bounded acceptance"):
                launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertEqual(launcher.read_json(directory / "worker-status.json")["status"], "failed")

    def test_permission_renewal_has_fresh_consent_and_never_installs_or_continues(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "permission-renewal-approved.json"
        approved = {"fixture": True}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": "fixture", "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", launcher.renew_permissions.STAGE, "--permission-renewal-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-completion"], ["--execute-approved-pilot-sample"],
                          ["--execute-approved-permission-renewal", "--job-label", "again"]):
                with self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher.renew_permissions, "queued_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "907"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-permission-renewal"])
        directory = root / "jobs" / launcher.renew_permissions.STAGE
        def completed(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [str(launcher.PERMISSION_RENEWAL_TASK / "renew_permissions.py"), "execute"])
            self.assertIn("--execute-approved-permission-renewal", command)
            launcher.write_json(directory / "result.json", {
                "schema": "sufficiency-pending-permission-renewal-v1", "stage": launcher.renew_permissions.STAGE,
                "review_sha256": launcher.digest(approved), "model_calls": 0,
                "pending_retained": True, "study_response_accepted": False,
                "authorizes_continuation": False, "local_approvals_installed": False, "storage_requests_used": 50,
            })
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "907"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher.renew_permissions, "queued_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued permission renewal"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher.renew_permissions, "queued_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertFalse(launcher.read_json(directory / "worker-status.json")["local_approvals_installed"])

    def test_pilot_single_sample_has_distinct_consent_and_no_labels_or_chaining(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "pilot-sample-approved.json"
        approved = {"fixture": True}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": "fixture", "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", launcher.pilot_diagnostic.STAGE, "--pilot-sample-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-pilot-diagnostics"], ["--execute-approved-validation-diagnostic"],
                          ["--execute-approved-pilot-sample", "--job-label", "replay"]):
                with self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher.pilot_diagnostic, "queued_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "906"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-pilot-sample"])
        directory = root / "jobs" / launcher.pilot_diagnostic.STAGE
        def completed(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [str(launcher.PILOT_SAMPLE_TASK / "pilot_diagnostic.py"), "execute"])
            self.assertIn("--execute-approved-pilot-sample", command)
            launcher.write_json(directory / "diagnostic.json", {
                "schema": "sufficiency-pilot-retry-diagnostic-v1", "stage": launcher.pilot_diagnostic.STAGE,
                "captured": {"review_sha256": launcher.digest(approved)},
                "model_requests": 1, "diagnostic_only": True, "pending_retained": True,
                "study_response_accepted": False, "authorizes_continuation": False, "capacity_expanded": False,
                "storage_requests_used": 60, "scorable_response": True,
            })
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "906"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher.pilot_diagnostic, "queued_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued pilot sample"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher.pilot_diagnostic, "queued_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertFalse(launcher.read_json(directory / "worker-status.json")["capacity_expanded"])

    def test_pilot_retry_and_numeric_stages_require_own_review_and_never_chain(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        for stage in launcher.pilot_failure.STAGES:
            with self.subTest(stage=stage):
                numeric = stage == launcher.pilot_failure.NUMERIC
                label = "numeric-01" if numeric else None
                path = self.storage / (stage + "-approved.json")
                approved = {"storage_request_limit": 100, "context": {"fixture": True},
                            "evaluation": {"storage_request_limit": 100, "max_model_requests": 12}}
                launcher.write_json(path, approved)
                review = {"review_path": str(path), "review_sha256": "fixture", "helpers": {}}
                args = [*self.args, "--stage", stage, "--pilot-diagnostics-review", str(path)]
                if label:
                    args += ["--job-label", label]
                with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
                    for extra in ([], ["--execute-approved-inspection"], ["--execute-approved-evaluation"]):
                        with self.assertRaises(SystemExit):
                            launcher.main([*args, *extra])
                    commands.assert_not_called()
                with patch.object(launcher.pilot_failure, "queued_review", return_value=review), patch.object(
                    launcher.subprocess, "check_output", side_effect=["", "905"]
                ), redirect_stdout(io.StringIO()):
                    launcher.main([*args, "--execute-approved-pilot-diagnostics"])
                directory = root / "jobs" / (stage + ("-" + label if label else ""))
                def completed(command, check):
                    self.assertTrue(check)
                    self.assertEqual(command[2:4], [
                        str(launcher.PILOT_DIAGNOSTICS_TASK / "pilot_failure.py"), "execute",
                    ])
                    self.assertIn("--execute-approved-pilot-diagnostics", command)
                    value = {
                        "schema": ("sufficiency-numeric-evaluation-result-v1" if numeric
                                   else "sufficiency-pilot-retry-inspection-v1"),
                        "stage": stage, "review_sha256": launcher.digest(approved),
                        "authorizes_continuation": False, "storage_requests_used": 40,
                        "model_calls": 0, "pending_retained": True, "pending_matches_failure": True,
                        "context": approved["context"], "numeric_capture_enabled": True,
                        "job_label": label, "model_requests": 4, "result": {"cell_complete": True},
                    }
                    launcher.write_json(directory / "result.json", value)
                with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "905"}), patch.object(
                    launcher.subprocess, "run", side_effect=completed
                ) as run, redirect_stdout(io.StringIO()):
                    with patch.object(launcher.pilot_failure, "queued_review", return_value={**review, "changed": True}):
                        with self.assertRaisesRegex(ValueError, "Queued pilot diagnostic"):
                            launcher.run_job(directory / "submission.json")
                        run.assert_not_called()
                    with patch.object(launcher.pilot_failure, "queued_review", return_value=review):
                        launcher.run_job(directory / "submission.json")
                        with self.assertRaises(FileExistsError):
                            launcher.run_job(directory / "submission.json")
                    run.assert_called_once()
                self.assertEqual(launcher.read_json(directory / "worker-status.json")["status"], "succeeded")

    def test_validation_inspection_requires_distinct_consent_and_never_chains(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "validation-inspection-approved.json"
        approved = {"fixture": True}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": "fixture",
                  "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "inspect-validation-failure",
                "--validation-inspection-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-inspection"], ["--execute-approved-evaluation"],
                          ["--execute-approved-validation-inspection", "--job-label", "retry"]):
                with self.subTest(extra=extra), self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher, "validation_inspection_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "902"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-validation-inspection"])
        directory = root / "jobs/inspect-validation-failure"
        def completed(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [str(launcher.VALIDATION_INSPECTION_TASK / "inspect_validation.py"), "execute"])
            self.assertIn("--execute-approved-validation-inspection", command)
            self.assertNotIn("--execute-approved-evaluation", command)
            launcher.write_json(directory / "inspection.json", {
                "schema": "sufficiency-validation-inspection-v1", "review_sha256": launcher.digest(approved),
                "model_calls": 0, "authorizes_continuation": False, "pending_matches_failure": True,
                "preceding_operation_succeeded": True, "inspection_requests_used": 40,
            })
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "902"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher, "validation_inspection_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued validation inspection"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher, "validation_inspection_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        status = launcher.read_json(directory / "worker-status.json")
        self.assertEqual(status["status"], "succeeded")
        self.assertEqual(status["model_calls"], 0)
        self.assertFalse(status["authorizes_continuation"])

    def test_validation_diagnostic_requires_own_consent_and_keeps_study_blocked(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "validation-diagnostic-approved.json"
        approved = {"fixture": True}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": "fixture", "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "diagnose-validation", "--validation-diagnostic-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-diagnostic"], ["--execute-approved-evaluation"],
                          ["--execute-approved-validation-diagnostic", "--job-label", "retry"]):
                with self.subTest(extra=extra), self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher, "validation_diagnostic_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "903"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-validation-diagnostic"])
        directory = root / "jobs/diagnose-validation"
        def completed(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [
                str(launcher.VALIDATION_DIAGNOSTIC_TASK / "validation_diagnostic.py"), "diagnose",
            ])
            self.assertIn("--execute-approved-validation-diagnostic", command)
            launcher.write_json(directory / "diagnostic.json", {
                "schema": "sufficiency-validation-diagnostic-v1", "captured": {"review_sha256": launcher.digest(approved)},
                "model_requests": 1, "diagnostic_only": True, "pending_retained": True,
                "study_response_accepted": False, "authorizes_continuation": False,
                "storage_requests_used": 70, "scorable_response": False,
            })
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "903"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher, "validation_diagnostic_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued validation diagnostic"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher, "validation_diagnostic_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        status = launcher.read_json(directory / "worker-status.json")
        self.assertTrue(status["diagnostic_recorded"])
        self.assertFalse(status["study_response_accepted"])
        self.assertFalse(status["authorizes_continuation"])

    def test_validation_resolution_requires_distinct_policy_and_never_chains(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "validation-resolution-approved.json"
        approved = {"fixture": True}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": "fixture", "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "resolve-validation", "--validation-resolution-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-resolution"], ["--execute-approved-validation-diagnostic"],
                          ["--execute-approved-validation-resolution", "--job-label", "retry"]):
                with self.subTest(extra=extra), self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher.validation_resolution, "queued_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "904"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-validation-resolution"])
        directory = root / "jobs/resolve-validation"
        def completed(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [
                str(launcher.VALIDATION_RESOLUTION_TASK / "validation_resolution.py"), "resolve",
            ])
            self.assertIn("--execute-approved-validation-resolution", command)
            launcher.write_json(directory / "resolution.json", {
                "schema": "sufficiency-validation-resolution-v1", "review_sha256": launcher.digest(approved),
                "resolved": True, "breached": False, "model_calls": 0, "pending_retained": False,
                "study_response_accepted": True, "authorizes_continuation": False,
                "storage_requests_used": 60, "full_scope_check": {"scope_approved": False},
            })
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "904"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher.validation_resolution, "queued_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued validation resolution"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher.validation_resolution, "queued_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        status = launcher.read_json(directory / "worker-status.json")
        self.assertTrue(status["study_response_accepted"])
        self.assertFalse(status["authorizes_continuation"])

    def test_eval_report_applies_replacement_annotation_and_binds_helper(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "report-approved.json"
        approved = {"max_model_requests": 0, "storage_request_limit": 1000}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": "fixture", "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "eval-report", "--evaluation-review", str(path),
                "--job-label", "report-01", "--execute-approved-evaluation"]
        with patch.object(launcher, "evaluation_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "905"]
        ), redirect_stdout(io.StringIO()):
            launcher.main(args)
        directory = root / "jobs/eval-report-report-01"
        def completed(*args, **kwargs):
            launcher.write_json(directory / "result.json", {
                "schema": "sufficiency-evaluation-job-result-v1", "stage": "report", "job_label": "report-01",
                "review_sha256": launcher.digest(approved), "authorizes_next_job": False,
                "model_requests": 0, "storage_requests_used": 100, "result": {"complete": True},
            })
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "905"}), patch.object(
            launcher, "evaluation_review", return_value=review
        ), patch.object(launcher.subprocess, "run", side_effect=completed) as run, patch.object(
            launcher.validation_resolution, "annotate_report"
        ) as annotate, redirect_stdout(io.StringIO()):
            with patch.object(launcher.validation_resolution, "implementation_hash", return_value="changed"):
                with self.assertRaisesRegex(ValueError, "report helper changed"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            launcher.run_job(directory / "submission.json")
            annotate.assert_called_once_with(root)

    def test_completion_stages_need_distinct_review_and_never_chain(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        for index, stage in enumerate(launcher.completion.STAGES):
            with self.subTest(stage=stage):
                path = self.storage / (stage + "-approved.json")
                approved = {"storage_request_limit": 100 if stage == "renew-sessions" else 1000}
                launcher.write_json(path, approved)
                review = {"review_path": str(path), "review_sha256": "fixture", "implementation_sha256": "fixture"}
                args = [*self.args, "--stage", stage, "--completion-review", str(path)]
                with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
                    for extra in ([], ["--execute-approved-evaluation"],
                                  ["--execute-approved-completion", "--job-label", "retry"]):
                        with self.assertRaises(SystemExit):
                            launcher.main([*args, *extra])
                    commands.assert_not_called()
                job_id = str(906 + index)
                with patch.object(launcher.completion, "queued_review", return_value=review), patch.object(
                    launcher.subprocess, "check_output", side_effect=["", job_id]
                ), redirect_stdout(io.StringIO()):
                    launcher.main([*args, "--execute-approved-completion"])
                directory = root / "jobs" / stage
                def completed(command, check):
                    self.assertEqual(command[2:4], [str(launcher.COMPLETION_TASK / "completion.py"), "execute"])
                    schema = ("sufficiency-session-renewal-result-v1" if stage == "renew-sessions"
                              else "sufficiency-remaining-preflight-result-v1")
                    launcher.write_json(directory / "result.json", {
                        "schema": schema, "stage": stage, "review_sha256": launcher.digest(approved),
                        "model_predictions": 0, "storage_requests_used": 50, "authorizes_continuation": False,
                        "authorized_scope": "full", "local_approval_installed": False,
                    })
                with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": job_id}), patch.object(
                    launcher.subprocess, "run", side_effect=completed
                ) as run, redirect_stdout(io.StringIO()):
                    with patch.object(launcher.completion, "queued_review", return_value={**review, "changed": True}):
                        with self.assertRaisesRegex(ValueError, "Queued completion"):
                            launcher.run_job(directory / "submission.json")
                        run.assert_not_called()
                    with patch.object(launcher.completion, "queued_review", return_value=review):
                        launcher.run_job(directory / "submission.json")
                        with self.assertRaises(FileExistsError):
                            launcher.run_job(directory / "submission.json")
                    run.assert_called_once()
                status = launcher.read_json(directory / "worker-status.json")
                self.assertEqual(status["model_predictions"], 0)
                self.assertFalse(status["authorizes_continuation"])

    def test_dry_run_and_master_discovery_do_not_submit(self):
        output = io.StringIO()
        with patch.object(launcher.subprocess, "check_output") as calls, redirect_stdout(output):
            launcher.main([*self.args, "--dry-run"])
        calls.assert_not_called()
        self.assertFalse(self.manifest.exists())
        script = output.getvalue()
        self.assertIn("#SBATCH --mail-type=ALL", script)
        self.assertIn("#SBATCH --no-requeue", script)
        self.assertNotIn("--gres", script)
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)
        listed = subprocess.check_output(["bash", str(TASK.parent / "run_cluster_task.sh"), "--list"], text=True)
        self.assertIn(TASK.name, listed.splitlines())
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            launcher.main([*self.args, "--stage", "preflight"])

    def test_records_intent_and_blocks_duplicate_or_active_jobs(self):
        plan = self.submit()
        self.assertEqual(plan["status"], "submitted")
        self.assertEqual(plan["job_id"], "123")
        with patch.object(launcher.subprocess, "check_output") as calls:
            with self.assertRaisesRegex(ValueError, "already recorded"):
                launcher.main(self.args)
            calls.assert_not_called()
        with patch.object(launcher.subprocess, "check_output", return_value="master-openai-other\n") as calls:
            with self.assertRaisesRegex(ValueError, "already active"):
                launcher.main([*self.args, "--run-id", "other"])
            self.assertEqual(calls.call_count, 1)

    def test_master_pull_dispatches_to_the_new_launcher(self):
        binaries = self.storage / "bin"
        interpreter = self.storage / ".conda/envs/master-openai/bin/python"
        binaries.mkdir()
        interpreter.parent.mkdir(parents=True)
        git = binaries / "git"
        git.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$HOME/git-args"\n')
        interpreter.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        git.chmod(0o700)
        interpreter.chmod(0o700)
        with patch.dict(launcher.os.environ, {
            "HOME": str(self.storage),
            "PATH": str(binaries) + launcher.os.pathsep + launcher.os.environ["PATH"],
        }):
            output = subprocess.check_output([
                "bash", str(TASK.parent / "run_cluster_task.sh"),
                "--pull", TASK.name, "--stage", "prepare", "--dry-run",
            ], text=True)
        self.assertEqual((self.storage / "git-args").read_text().splitlines(),
                         ["-C", str(TASK.parent.parent), "pull", "--ff-only"])
        self.assertEqual(output.splitlines(), [
            str(TASK / "cluster/submit_jobs.py"), "--stage", "prepare", "--dry-run",
        ])

    def test_lost_submission_response_preserves_intent(self):
        with patch.object(launcher.subprocess, "check_output", side_effect=["", RuntimeError("lost reply")]):
            with self.assertRaises(RuntimeError):
                launcher.main(self.args)
        self.assertEqual(launcher.read_json(self.manifest)["status"], "submission_unconfirmed")
        with patch.object(launcher.subprocess, "check_output") as calls, self.assertRaises(ValueError):
            launcher.main(self.args)
        calls.assert_not_called()

    def test_inspection_requires_consent_and_dispatches_only_the_bounded_helper(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        args = [*self.args, "--stage", "inspect-storage"]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                launcher.main(args)
            commands.assert_not_called()
        with patch.object(launcher.subprocess, "check_output", side_effect=["", "456"]), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-inspection"])
        directory = root / "jobs/inspect-storage"
        self.assertIn("AzureCliCredential", (directory / "submit.sbatch").read_text())

        def inspected(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2], str(TASK / "cluster/inspect_storage.py"))
            self.assertIn("--execute-approved-inspection", command)
            launcher.write_json(directory / "inspection.json", {
                "schema": "sufficiency-storage-inspection-v1", "authorizes_inference": False,
                "model_calls": 0, "inspection_request_limit": 100, "inspection_requests_used": 20,
            })

        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "456"}), patch.object(
            launcher.subprocess, "run", side_effect=inspected
        ) as run, redirect_stdout(io.StringIO()):
            original_hash = launcher.file_hash
            with patch.object(launcher, "file_hash", side_effect=lambda p: (
                "changed" if Path(p) == TASK / "cluster/inspect_storage.py" else original_hash(p)
            )):
                with self.assertRaisesRegex(ValueError, "inspection implementation changed"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertTrue(launcher.read_json(directory / "worker-status.json")["inspected"])

    def test_worker_runs_only_preparation_and_blocks_reentry(self):
        self.submit()
        root = self.directory.parent.parent

        def prepared(command, check):
            self.assertTrue(check)
            self.assertEqual(command[3], "prepare")
            self.assertNotIn("--execute-approved-stage", command)
            launcher.write_json(root / "study.json", self.study)
            launcher.write_json(root / "prepared.json", {})
            launcher.write_json(root / "approval.template.json", {})

        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "123"}), patch.object(
            launcher.subprocess, "run", side_effect=prepared
        ) as run, redirect_stdout(io.StringIO()):
            launcher.run_job(self.manifest)
            self.assertEqual(launcher.read_json(self.directory / "worker-status.json")["status"], "succeeded")
            with self.assertRaises(FileExistsError):
                launcher.run_job(self.manifest)
            self.assertEqual(run.call_count, 1)

    def test_one_shot_job_needs_distinct_review_consent_and_cannot_reenter(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        review_path = self.storage / "one-shot-review.json"
        review = {"review_path": str(review_path), "review_sha256": "fixture",
                  "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "diagnose-smoke", "--review", str(review_path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-stage"], ["--execute-approved-inspection"],
                          ["--execute-approved-diagnostic", "--job-label", "again"]):
                with self.subTest(extra=extra), self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher, "diagnostic_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "456"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-diagnostic"])
        directory = root / "jobs/diagnose-smoke"

        def diagnosed(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [str(launcher.FAILURE_TASK / "one_shot.py"), "diagnose"])
            self.assertIn("--execute-approved-diagnostic", command)
            self.assertNotIn("--execute-approved-stage", command)
            launcher.write_json(directory / "diagnostic.json", {
                "schema": "sufficiency-one-shot-diagnostic-v1", "pending_retained": True,
                "completes_smoke": False, "authorizes_continuation": False,
                "captured": {"attempt": 2}, "model_requests": 1,
                "storage_requests_used": 60, "scorable_response": False,
            })

        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "456"}), patch.object(
            launcher.subprocess, "run", side_effect=diagnosed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher, "diagnostic_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued one-shot"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher, "diagnostic_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        status = launcher.read_json(directory / "worker-status.json")
        self.assertTrue(status["diagnostic_recorded"])
        self.assertFalse(status["completes_smoke"])
        self.assertTrue(status["pending_retained"])

    def test_resolution_job_requires_distinct_consent_and_runs_storage_only_once(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        review_path = self.storage / "resolution-review.json"
        review = {"review_path": str(review_path), "review_sha256": "fixture",
                  "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "resolve-smoke", "--resolution-review", str(review_path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-stage"], ["--execute-approved-diagnostic"],
                          ["--execute-approved-inspection"],
                          ["--execute-approved-resolution", "--job-label", "again"]):
                with self.subTest(extra=extra), self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher, "resolution_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "789"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-resolution"])
        directory = root / "jobs/resolve-smoke"

        def resolved(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [str(launcher.RESOLUTION_TASK / "resolution.py"), "resolve"])
            self.assertIn("--execute-approved-resolution", command)
            self.assertNotIn("--execute-approved-stage", command)
            launcher.write_json(directory / "resolution.json", {
                "schema": "sufficiency-smoke-resolution-v1", "resolved": True, "breached": False,
                "pending_retained": False, "completes_smoke": False, "authorizes_continuation": False,
                "captured": {"attempt": 2}, "model_calls": 0, "storage_requests_used": 60,
            })

        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "789"}), patch.object(
            launcher.subprocess, "run", side_effect=resolved
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher, "resolution_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued resolution"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher, "resolution_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        status = launcher.read_json(directory / "worker-status.json")
        self.assertTrue(status["resolved"])
        self.assertEqual(status["model_calls"], 0)
        self.assertFalse(status["completes_smoke"])
        self.assertFalse(status["authorizes_continuation"])

    def test_smoke_continuation_job_requires_its_own_review_and_consent(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        review_path = self.storage / "continuation-review.json"
        review = {"review_path": str(review_path), "review_sha256": "fixture",
                  "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "continue-smoke", "--continuation-review", str(review_path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in ([], ["--execute-approved-stage"], ["--execute-approved-resolution"],
                          ["--execute-approved-diagnostic"], ["--execute-approved-inspection"],
                          ["--execute-approved-continuation", "--job-label", "again"]):
                with self.subTest(extra=extra), self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher, "continuation_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "890"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-continuation"])
        directory = root / "jobs/continue-smoke"

        def completed(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [str(launcher.CONTINUATION_TASK / "continuation.py"), "continue"])
            self.assertIn("--execute-approved-continuation", command)
            self.assertNotIn("--execute-approved-stage", command)
            launcher.write_json(directory / "continuation.json", {
                "schema": "sufficiency-smoke-continuation-v1", "smoke_complete": True,
                "resolved_sample_reused": True, "new_predictions": 21,
                "authorizes_validation": False, "model_requests": 21, "storage_requests_used": 1500,
            })

        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "890"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher, "continuation_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued continuation"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher, "continuation_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        status = launcher.read_json(directory / "worker-status.json")
        self.assertTrue(status["smoke_complete"])
        self.assertEqual(status["model_requests"], 21)
        self.assertFalse(status["authorizes_validation"])

    def test_evaluation_job_binds_stage_label_review_and_runs_one_batch_only(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        path = self.storage / "evaluation-review.json"
        approved = {"max_model_requests": 1200, "storage_request_limit": 73760}
        launcher.write_json(path, approved)
        review = {"review_path": str(path), "review_sha256": "fixture",
                  "implementation_sha256": "fixture"}
        args = [*self.args, "--stage", "eval-validate", "--evaluation-review", str(path)]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            for extra in (
                [], ["--execute-approved-evaluation"],
                ["--job-label", "pilot-01", "--execute-approved-stage"],
                ["--job-label", "pilot-01", "--execute-approved-continuation"],
            ):
                with self.subTest(extra=extra), self.assertRaises(SystemExit):
                    launcher.main([*args, *extra])
            commands.assert_not_called()
        with patch.object(launcher, "evaluation_review", return_value=review) as check, patch.object(
            launcher.subprocess, "check_output", side_effect=["", "901"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--job-label", "pilot-01", "--execute-approved-evaluation"])
            self.assertEqual(check.call_args.args[2:], ("validate", "pilot-01"))
        directory = root / "jobs/eval-validate-pilot-01"
        def completed(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2:4], [str(launcher.EVALUATION_TASK / "evaluation.py"), "execute"])
            self.assertIn("--execute-approved-evaluation", command)
            self.assertNotIn("--execute-approved-stage", command)
            launcher.write_json(directory / "result.json", {
                "schema": "sufficiency-evaluation-job-result-v1", "stage": "validate", "job_label": "pilot-01",
                "review_sha256": launcher.digest(approved), "authorizes_next_job": False,
                "model_requests": 314, "storage_requests_used": 1000, "result": {"batch_rows": 314},
            })
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "901"}), patch.object(
            launcher.subprocess, "run", side_effect=completed
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher, "evaluation_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued evaluation"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher, "evaluation_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        status = launcher.read_json(directory / "worker-status.json")
        self.assertEqual(status["result"], {"batch_rows": 314})
        self.assertFalse(status["authorizes_next_job"])

    def test_failure_inspection_pins_review_and_dispatches_no_model_stage(self):
        root = self.directory.parent.parent
        launcher.write_json(root / "study.json", self.study)
        launcher.write_json(root / "prepared.json", {})
        failure = root / "failures/smoke.json"
        review = {"failure_path": str(failure), "inspector_sha256": "fixture",
                  "context": {"request_sha256": "fixture"}}
        old_marker = root / "jobs/inspect-failure/inspection.started"
        launcher.write_json(old_marker, {"old_failed_job": True})
        args = [*self.args, "--stage", "inspect-failure", "--failure", str(failure),
                "--job-label", "auth-02"]
        with patch.object(launcher.subprocess, "check_output") as commands, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                launcher.main(args)
            commands.assert_not_called()
        with patch.object(launcher, "failure_review", return_value=review), patch.object(
            launcher.subprocess, "check_output", side_effect=["", "456"]
        ), redirect_stdout(io.StringIO()):
            launcher.main([*args, "--execute-approved-inspection"])
        directory = root / "jobs/inspect-failure-auth-02"
        self.assertIn("AzureCliCredential", (directory / "submit.sbatch").read_text())

        def inspected(command, check):
            self.assertTrue(check)
            self.assertEqual(command[2], str(launcher.FAILURE_TASK / "inspect_failure.py"))
            self.assertNotIn("--execute-approved-stage", command)
            self.assertEqual(command[command.index("--failure") + 1], str(failure))
            self.assertEqual(command[command.index("--job-label") + 1], "auth-02")
            launcher.write_json(directory / "inspection.json", {
                "schema": "sufficiency-failure-inspection-v1", "authorizes_inference": False,
                "model_calls": 0, "inspection_request_limit": 100, "inspection_requests_used": 30,
            })

        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "456"}), patch.object(
            launcher.subprocess, "run", side_effect=inspected
        ) as run, redirect_stdout(io.StringIO()):
            with patch.object(launcher, "failure_review", return_value={**review, "changed": True}):
                with self.assertRaisesRegex(ValueError, "Queued failure evidence"):
                    launcher.run_job(directory / "submission.json")
                run.assert_not_called()
            with patch.object(launcher, "failure_review", return_value=review):
                launcher.run_job(directory / "submission.json")
                with self.assertRaises(FileExistsError):
                    launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertTrue(launcher.read_json(directory / "worker-status.json")["inspected"])
        self.assertEqual(launcher.read_json(old_marker), {"old_failed_job": True})

    def test_worker_refuses_changed_provenance_and_records_preparation_failure(self):
        self.submit()
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "123"}), patch.object(
            launcher.subprocess, "run"
        ) as run:
            with patch.object(launcher, "signature", return_value={"changed": True}):
                with self.assertRaisesRegex(ValueError, "provenance changed"):
                    launcher.run_job(self.manifest)
            run.assert_not_called()
            run.side_effect = subprocess.CalledProcessError(1, ["prepare"])
            with self.assertRaises(subprocess.CalledProcessError):
                launcher.run_job(self.manifest)
        self.assertEqual(launcher.read_json(self.directory / "worker-status.json")["status"], "failed")
        self.assertTrue((self.directory / "worker.started").exists())

    def model_fixture(self, scope="pilot"):
        self.root = self.directory.parent.parent
        self.control = self.storage / "control"
        self.approval = self.control / "model-approval.json"
        self.storage_approval = self.control / "cloud-approval.json"
        launcher.write_json(self.root / "study.json", self.study)
        launcher.write_json(self.root / "prepared.json", {})
        approval = {"scope": scope, "authority_sha256": "authority", "storage_reserve_usd": "5.30"}
        launcher.write_json(self.approval, approval)
        launcher.write_json(self.root / "authorization.json", {"approval": approval})
        launcher.write_json(self.storage_approval, {
            "authority_sha256": "authority", "storage": {"reserve_usd": "5.30"},
        })
        for mock in (
            patch.object(launcher, "CONTROL", self.control),
            patch.object(launcher, "check_approval"),
            patch.object(launcher, "validate_storage"),
            patch.object(launcher, "binding_at", return_value={}),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def submit_model(self, stage, label=None):
        args = [*self.args, "--stage", stage, "--execute-approved-stage"]
        if stage == "preflight":
            args += ["--approval", str(self.approval)]
        if label is not None:
            args += ["--job-label", label]
        with patch.object(launcher.subprocess, "check_output", side_effect=["", "123"]), redirect_stdout(io.StringIO()):
            launcher.main(args)
        return launcher.job_directory(self.root, stage, label)

    def test_model_stages_require_separate_consent_and_correct_flags(self):
        with patch.object(launcher.subprocess, "check_output") as calls, redirect_stderr(io.StringIO()):
            for stage in launcher.MODEL_STAGES:
                with self.subTest(stage=stage), self.assertRaises(SystemExit):
                    launcher.main([*self.args, "--stage", stage])
            for flags in (
                ["--stage", "preflight", "--execute-approved-stage"],
                ["--stage", "smoke", "--execute-approved-stage", "--approval", "/unused"],
                ["--stage", "prepare", "--execute-approved-stage"],
                ["--stage", "inspect-storage", "--job-label", "again"],
                ["--stage", "smoke", "--execute-approved-stage", "--execute-approved-inspection"],
            ):
                with self.subTest(flags=flags), self.assertRaises(SystemExit):
                    launcher.main([*self.args, *flags])
            calls.assert_not_called()

    def test_model_stages_dispatch_once_and_keep_job_local_results(self):
        self.model_fixture(scope="full")
        for stage in launcher.MODEL_STAGES:
            with self.subTest(stage=stage):
                directory = self.submit_model(stage)
                script = (directory / "submit.sbatch").read_text()
                self.assertIn("AzureCliCredential", script)
                subprocess.run(["bash", "-n"], input=script, text=True, check=True)

                def completed(command, check):
                    self.assertTrue(check)
                    self.assertEqual(command[2:4], [str(TASK / "run_experiment.py"), stage])
                    self.assertIn("--execute-approved-stage", command)
                    self.assertEqual("--approval" in command, stage == "preflight")
                    self.assertNotIn("--execute-approved-inspection", command)
                    launcher.write_json(self.root / "status" / f"{stage}.json", {
                        "status": "succeeded", "result": {"fixture": stage},
                    })

                with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "123"}), patch.object(
                    launcher.subprocess, "run", side_effect=completed
                ) as run, redirect_stdout(io.StringIO()):
                    launcher.run_job(directory / "submission.json")
                    run.assert_called_once()
                self.assertEqual(launcher.read_json(directory / "result.json")["result"], {"fixture": stage})
                self.assertEqual(launcher.read_json(directory / "worker-status.json")["status"], "succeeded")

    def test_model_jobs_recheck_approvals_and_prepared_hash_before_dispatch(self):
        self.model_fixture()
        directory = self.submit_model("validate", "01")
        manifest = directory / "submission.json"
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "123"}), patch.object(
            launcher.subprocess, "run"
        ) as run:
            for path in (self.root / "authorization.json", self.storage_approval, self.root / "prepared.json"):
                original = launcher.read_json(path)
                launcher.write_json(path, {**original, "changed": True})
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "Queued model/storage"):
                    launcher.run_job(manifest)
                launcher.write_json(path, original)
            with patch.object(launcher, "check_approval", side_effect=ValueError("expired")):
                with self.assertRaisesRegex(ValueError, "expired"):
                    launcher.run_job(manifest)
            plan = launcher.read_json(manifest)
            launcher.write_json(manifest, {**plan, "model_stage_approved": False})
            with self.assertRaisesRegex(ValueError, "explicit model-stage"):
                launcher.run_job(manifest)
            run.assert_not_called()
        self.assertFalse((directory / "worker.started").exists())

    def test_model_reviews_reject_mismatch_before_submission(self):
        self.model_fixture()
        for mutation in (
            {"authority_sha256": "different"}, {"storage_reserve_usd": "4.00"},
        ):
            approval = launcher.read_json(self.approval)
            launcher.write_json(self.approval, {**approval, **mutation})
            with patch.object(launcher.subprocess, "check_output") as calls:
                with self.assertRaisesRegex(ValueError, "approvals differ"):
                    launcher.main([*self.args, "--stage", "preflight", "--approval", str(self.approval),
                                   "--execute-approved-stage"])
                calls.assert_not_called()
            launcher.write_json(self.approval, approval)
        for stage in ("seal", "test"):
            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, "full-study"):
                self.submit_model(stage)
        with patch.object(launcher, "check_approval", side_effect=ValueError("unapproved")):
            with self.assertRaisesRegex(ValueError, "unapproved"):
                self.submit_model("smoke")
        with patch.object(launcher, "validate_storage", side_effect=ValueError("expired storage")):
            with self.assertRaisesRegex(ValueError, "expired storage"):
                self.submit_model("smoke")

    def test_named_batch_failure_keeps_markers_and_never_retries(self):
        self.model_fixture()
        directory = self.submit_model("validate", "01")
        with self.assertRaisesRegex(ValueError, "already recorded"):
            self.submit_model("validate", "01")
        with patch.dict(launcher.os.environ, {"SLURM_JOB_ID": "123"}), patch.object(
            launcher.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["validate"])
        ) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                launcher.run_job(directory / "submission.json")
            with self.assertRaises(FileExistsError):
                launcher.run_job(directory / "submission.json")
            run.assert_called_once()
        self.assertEqual(launcher.read_json(directory / "worker-status.json")["status"], "failed")
        self.assertTrue((directory / "worker.started").is_file())
        self.assertFalse((directory / "result.json").exists())


if __name__ == "__main__":
    unittest.main()
