#!/usr/bin/env python3
"""Submit one offline preparation or explicitly approved, bounded cloud-stage job."""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK))

from sufficiency import check_approval, root_at, signature
from protocol import digest, exclusive_lock, external_path, file_hash, read_json, slug, write_json
from cost_control import CONTROL, money
from renew_storage import binding_at, validate as validate_storage

FAILURE_TASK = TASK.parent / "recover-openai-sufficiency-smoke"
sys.path.insert(0, str(FAILURE_TASK))
from inspect_failure import queued_review as failure_review
from one_shot import queued_review as diagnostic_review

RESOLUTION_TASK = TASK.parent / "resolve-openai-sufficiency-smoke"
sys.path.insert(0, str(RESOLUTION_TASK))
from resolution import queued_review as resolution_review

CONTINUATION_TASK = TASK.parent / "continue-openai-sufficiency-smoke"
sys.path.insert(0, str(CONTINUATION_TASK))
from continuation import queued_review as continuation_review

EVALUATION_TASK = TASK.parent / "run-openai-sufficiency-evaluation"
sys.path.insert(0, str(EVALUATION_TASK))
from evaluation import STAGES as SAFE_EVAL_STAGES, queued_review as evaluation_review

VALIDATION_INSPECTION_TASK = TASK.parent / "inspect-openai-sufficiency-validation"
sys.path.insert(0, str(VALIDATION_INSPECTION_TASK))
from inspect_validation import STAGE as VALIDATION_INSPECTION_STAGE, queued_review as validation_inspection_review

VALIDATION_DIAGNOSTIC_TASK = TASK.parent / "diagnose-openai-sufficiency-validation"
sys.path.insert(0, str(VALIDATION_DIAGNOSTIC_TASK))
from validation_diagnostic import STAGE as VALIDATION_DIAGNOSTIC_STAGE, queued_review as validation_diagnostic_review

VALIDATION_RESOLUTION_TASK = TASK.parent / "resolve-openai-sufficiency-validation"
sys.path.insert(0, str(VALIDATION_RESOLUTION_TASK))
import validation_resolution

COMPLETION_TASK = TASK.parent / "complete-openai-sufficiency"
sys.path.insert(0, str(COMPLETION_TASK))
import completion

PILOT_DIAGNOSTICS_TASK = TASK.parent / "inspect-openai-sufficiency-pilot-retry"
sys.path.insert(0, str(PILOT_DIAGNOSTICS_TASK))
import pilot_failure

PILOT_SAMPLE_TASK = TASK.parent / "diagnose-openai-sufficiency-pilot-retry"
sys.path.insert(0, str(PILOT_SAMPLE_TASK))
import pilot_diagnostic

PERMISSION_RENEWAL_TASK = TASK.parent / "renew-openai-sufficiency-permissions"
sys.path.insert(0, str(PERMISSION_RENEWAL_TASK))
import renew_permissions

PILOT_RESOLUTION_TASK = TASK.parent / "resolve-openai-sufficiency-pilot-retry"
sys.path.insert(0, str(PILOT_RESOLUTION_TASK))
import pilot_resolution

AMENDMENT_TASK = TASK.parent / "amend-openai-sufficiency-scoring"
sys.path.insert(0, str(AMENDMENT_TASK))
import amend_scoring

CANONICAL_TASK = TASK.parent / "canonicalize-openai-sufficiency-scoring"
sys.path.insert(0, str(CANONICAL_TASK))
import canonical_scoring

CACHED_COMPLETION_TASK = TASK.parent / "finish-openai-sufficiency-validation"
sys.path.insert(0, str(CACHED_COMPLETION_TASK))
import cached_completion
import runner_binding

TOKEN_WINDOW_TASK = TASK.parent / "run-openai-sufficiency-token-windows"
sys.path.insert(0, str(TOKEN_WINDOW_TASK))
import token_windows

MODEL_STAGES = ("preflight", "smoke", "validate", "seal", "test", "report")
INSPECTION_STAGES = ("inspect-storage", "inspect-failure")
EVALUATION_STAGES = tuple("eval-" + stage for stage in SAFE_EVAL_STAGES)
STAGES = ("prepare", *INSPECTION_STAGES, *MODEL_STAGES, "diagnose-smoke", "resolve-smoke", "continue-smoke",
          VALIDATION_INSPECTION_STAGE,
          VALIDATION_DIAGNOSTIC_STAGE,
          validation_resolution.STAGE,
          *completion.STAGES,
          *pilot_failure.STAGES,
          pilot_diagnostic.STAGE,
          renew_permissions.STAGE,
          pilot_resolution.STAGE,
          *amend_scoring.STAGES,
          *canonical_scoring.STAGES,
          cached_completion.STAGE,
          *token_windows.policy.STAGES,
          *EVALUATION_STAGES)


def directive(value):
    if not value or any(c.isspace() for c in value) or "#" in value:
        raise ValueError("Invalid SLURM directive.")
    return value


def exclusive_json(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def job_directory(root, stage, label=None):
    return root / "jobs" / (stage if label is None else stage + "-" + slug(label))


def model_review(root, stage, approval_path, study):
    if read_json(root / "study.json") != study:
        raise ValueError("Prepared study differs from current source.")
    path = external_path(approval_path) if stage == "preflight" else root / "authorization.json"
    value = read_json(path)
    approval = value if stage == "preflight" else value["approval"]
    check_approval(approval, digest(study), study["config"])
    storage_path = CONTROL / "cloud-approval.json"
    storage = read_json(storage_path)
    validate_storage(storage, binding_at(), root)
    if (approval["authority_sha256"] != storage["authority_sha256"]
            or money(approval["storage_reserve_usd"]) != money(storage["storage"]["reserve_usd"])):
        raise ValueError("Model and storage approvals differ.")
    if stage in ("seal", "test") and approval["scope"] != "full":
        raise ValueError("Sealing and final test require separate full-study approval.")
    return {
        "approval_path": str(path), "approval_sha256": file_hash(path),
        "storage_approval_sha256": file_hash(storage_path),
        "prepared_sha256": file_hash(root / "prepared.json"),
    }


def render(args, manifest):
    directory = manifest.parent
    return "\n".join([
        "#!/usr/bin/env bash",
        "#SBATCH --job-name=master-openai-sufficiency-" + args.stage,
        "#SBATCH --partition=" + directive(args.partition),
        "#SBATCH --time=" + directive(args.time),
        "#SBATCH --mem=8G",
        "#SBATCH --ntasks=1",
        "#SBATCH --cpus-per-task=2",
        "#SBATCH --no-requeue",
        "#SBATCH --mail-user=" + directive(args.mail_user),
        "#SBATCH --mail-type=ALL",
        "#SBATCH --output=" + directive(str(directory / "slurm-%j.out")),
        "#SBATCH --error=" + directive(str(directory / "slurm-%j.err")),
        "set -euo pipefail", "umask 077",
        "module load anaconda", "source activate master-openai",
        "export PYTHONUNBUFFERED=1",
        *(['export PATH="$PATH:$HOME/.local/share/master-azure-cli/bin"',
           "export AZURE_TOKEN_CREDENTIALS=AzureCliCredential"] if args.stage != "prepare" else []),
        shlex.join(["python", "-u", str(Path(__file__).resolve()), "--execute", str(manifest)]),
        "",
    ])


def submit(args):
    storage = external_path(args.storage)
    run_id = slug(args.run_id)
    root = root_at(storage, run_id)
    source = external_path(args.source_run or storage / "openai-runs/openai-prompt-01")
    current = signature(source)
    if (root / "study.json").exists() and read_json(root / "study.json") != current:
        raise ValueError("Keep the existing run; select a new --run-id.")
    if args.stage != "prepare" and not (root / "prepared.json").is_file():
        raise ValueError("Complete offline preparation before requesting a cloud stage.")
    review = model_review(root, args.stage, args.approval, current) if args.stage in MODEL_STAGES else None
    failure = failure_review(root, external_path(args.failure)) if args.stage == "inspect-failure" else None
    diagnostic = diagnostic_review(root, external_path(args.review)) if args.stage == "diagnose-smoke" else None
    resolution = resolution_review(root, external_path(args.resolution_review)) if args.stage == "resolve-smoke" else None
    continuation = continuation_review(root, external_path(args.continuation_review)) if args.stage == "continue-smoke" else None
    evaluation = (evaluation_review(root, external_path(args.evaluation_review), args.stage[5:], args.job_label)
                  if args.stage in EVALUATION_STAGES else None)
    validation_inspection = (validation_inspection_review(root, external_path(args.validation_inspection_review))
                             if args.stage == VALIDATION_INSPECTION_STAGE else None)
    validation_diagnostic = (validation_diagnostic_review(root, external_path(args.validation_diagnostic_review))
                             if args.stage == VALIDATION_DIAGNOSTIC_STAGE else None)
    resolved_validation = (validation_resolution.queued_review(root, external_path(args.validation_resolution_review))
                           if args.stage == validation_resolution.STAGE else None)
    completion_review = (completion.queued_review(root, external_path(args.completion_review), args.stage)
                         if args.stage in completion.STAGES else None)
    pilot_diagnostics_review = (
        pilot_failure.queued_review(root, external_path(args.pilot_diagnostics_review), args.stage, args.job_label)
        if args.stage in pilot_failure.STAGES else None
    )
    pilot_sample_review = (
        pilot_diagnostic.queued_review(root, external_path(args.pilot_sample_review))
        if args.stage == pilot_diagnostic.STAGE else None
    )
    permission_renewal_review = (
        renew_permissions.queued_review(root, external_path(args.permission_renewal_review))
        if args.stage == renew_permissions.STAGE else None
    )
    pilot_resolution_review = (
        pilot_resolution.queued_review(root, external_path(args.pilot_resolution_review))
        if args.stage == pilot_resolution.STAGE else None
    )
    amendment_review = (
        amend_scoring.queued_review(root, external_path(args.amendment_review), args.stage, args.job_label)
        if args.stage in amend_scoring.STAGES else None
    )
    canonical_review = (
        canonical_scoring.queued_review(root, external_path(args.canonical_review), args.stage, args.job_label)
        if args.stage in canonical_scoring.STAGES else None
    )
    cached_completion_review = (
        cached_completion.queued_review(root, external_path(args.cached_completion_review))
        if args.stage == cached_completion.STAGE else None
    )
    token_window_review = (
        token_windows.queued_review(root, external_path(args.token_window_review), args.stage, args.job_label)
        if args.stage in token_windows.policy.STAGES else None
    )
    if args.stage in ("canonical-validate", "canonical-test") and (root / "token-window-policy.json").exists():
        raise ValueError("Installed token-window policy requires window-validate/window-test.")
    directory = job_directory(root, args.stage, args.job_label)
    manifest = directory / "submission.json"
    script = render(args, manifest)
    if args.dry_run:
        print(script)
        return
    with exclusive_lock(Path.home() / ".local/state/master-openai/.submission.lock"):
        if manifest.exists() or (directory / "worker.started").exists():
            raise ValueError("Submission already recorded; inspect its job and evidence before retrying.")
        names = subprocess.check_output(
            ["squeue", "--me", "--noheader", "--format=%j"], text=True
        )
        if any(name.startswith("master-openai-") for name in names.splitlines()):
            raise ValueError("A Master OpenAI job is already active.")
        directory.mkdir(parents=True, exist_ok=True)
        script_path = directory / "submit.sbatch"
        with script_path.open("x") as stream:
            stream.write(script)
        plan = {
            "schema": "openai-sufficiency-cluster-job-v1",
            "status": "submission_unconfirmed", "cloud_access": args.stage != "prepare",
            "stage": args.stage, "inspection_approved": args.execute_approved_inspection,
            "model_stage_approved": args.execute_approved_stage, "job_label": args.job_label,
            "diagnostic_approved": args.execute_approved_diagnostic,
            "resolution_approved": args.execute_approved_resolution,
            "continuation_approved": args.execute_approved_continuation,
            "evaluation_approved": args.execute_approved_evaluation,
            "validation_inspection_approved": args.execute_approved_validation_inspection,
            "validation_diagnostic_approved": args.execute_approved_validation_diagnostic,
            "validation_resolution_approved": args.execute_approved_validation_resolution,
            "completion_approved": args.execute_approved_completion,
            "pilot_diagnostics_approved": args.execute_approved_pilot_diagnostics,
            "pilot_sample_approved": args.execute_approved_pilot_sample,
            "permission_renewal_approved": args.execute_approved_permission_renewal,
            "pilot_resolution_approved": args.execute_approved_pilot_resolution,
            "amendment_approved": args.execute_approved_amendment,
            "canonical_approved": args.execute_approved_canonical,
            "cached_completion_approved": args.execute_approved_cached_completion,
            "token_window_approved": args.execute_approved_token_window,
            "storage": str(storage), "run_id": run_id, "source": str(source),
            "study_sha256": digest(current), "launcher_sha256": file_hash(Path(__file__)),
            "script_sha256": file_hash(script_path),
        }
        if args.stage == "inspect-storage":
            plan["inspection_sha256"] = file_hash(TASK / "cluster/inspect_storage.py")
        if review is not None:
            plan["model_review"] = review
        if failure is not None:
            plan["failure_review"] = failure
        if diagnostic is not None:
            plan["diagnostic_review"] = diagnostic
        if resolution is not None:
            plan["resolution_review"] = resolution
        if continuation is not None:
            plan["continuation_review"] = continuation
        if evaluation is not None:
            plan["evaluation_review"] = evaluation
        if validation_inspection is not None:
            plan["validation_inspection_review"] = validation_inspection
        if validation_diagnostic is not None:
            plan["validation_diagnostic_review"] = validation_diagnostic
        if resolved_validation is not None:
            plan["validation_resolution_review"] = resolved_validation
        if completion_review is not None:
            plan["completion_review"] = completion_review
        if pilot_diagnostics_review is not None:
            plan["pilot_diagnostics_review"] = pilot_diagnostics_review
        if pilot_sample_review is not None:
            plan["pilot_sample_review"] = pilot_sample_review
        if permission_renewal_review is not None:
            plan["permission_renewal_review"] = permission_renewal_review
        if pilot_resolution_review is not None:
            plan["pilot_resolution_review"] = pilot_resolution_review
        if amendment_review is not None:
            plan["amendment_review"] = amendment_review
        if canonical_review is not None:
            plan["canonical_review"] = canonical_review
            if args.stage in canonical_scoring.runtime.STAGES:
                plan["runner_binding_sha256"] = runner_binding.implementation_hash()
        if cached_completion_review is not None:
            plan["cached_completion_review"] = cached_completion_review
        if token_window_review is not None:
            plan["token_window_review"] = token_window_review
        if args.stage == "eval-report":
            plan["validation_report_helper_sha256"] = validation_resolution.implementation_hash()
            plan["pilot_report_helper_sha256"] = pilot_resolution.implementation_hash()
        # A lost sbatch response must not trigger another submission.
        exclusive_json(manifest, plan)
        job_id = subprocess.check_output(
            ["sbatch", "--parsable", str(script_path)], text=True
        ).strip().split(";")[0]
        if not job_id.isdigit():
            raise ValueError("Submission unconfirmed; inspect the queue and saved evidence.")
        write_json(manifest, {**plan, "status": "submitted", "job_id": job_id})
    print(f"Submitted {args.stage} job {job_id}. Logs and status: {directory}")
    return job_id


def run_job(manifest):
    manifest = external_path(manifest)
    plan = read_json(manifest)
    root = root_at(plan["storage"], plan["run_id"])
    stage = plan.get("stage", "prepare")
    if stage not in STAGES or (stage in INSPECTION_STAGES and plan.get("inspection_approved") is not True):
        raise ValueError("Unknown stage or missing explicit inspection approval.")
    if stage in MODEL_STAGES and plan.get("model_stage_approved") is not True:
        raise ValueError("Missing explicit model-stage approval.")
    if stage == "diagnose-smoke" and plan.get("diagnostic_approved") is not True:
        raise ValueError("Missing separate one-shot diagnostic approval.")
    if stage == "resolve-smoke" and plan.get("resolution_approved") is not True:
        raise ValueError("Missing separate Storage-only resolution approval.")
    if stage == "continue-smoke" and plan.get("continuation_approved") is not True:
        raise ValueError("Missing separate remaining-smoke approval.")
    if stage in EVALUATION_STAGES and plan.get("evaluation_approved") is not True:
        raise ValueError("Missing separate evaluation-job approval.")
    if stage == VALIDATION_INSPECTION_STAGE and plan.get("validation_inspection_approved") is not True:
        raise ValueError("Missing separate validation-failure inspection approval.")
    if stage == VALIDATION_DIAGNOSTIC_STAGE and plan.get("validation_diagnostic_approved") is not True:
        raise ValueError("Missing separate one-shot validation diagnostic approval.")
    if stage == validation_resolution.STAGE and plan.get("validation_resolution_approved") is not True:
        raise ValueError("Missing separate recorded-response validation resolution approval.")
    if stage in completion.STAGES and plan.get("completion_approved") is not True:
        raise ValueError("Missing separate completion-stage approval.")
    if stage in pilot_failure.STAGES and plan.get("pilot_diagnostics_approved") is not True:
        raise ValueError("Missing separate pilot diagnostics approval.")
    if stage == pilot_diagnostic.STAGE and plan.get("pilot_sample_approved") is not True:
        raise ValueError("Missing separate one-sample pilot approval.")
    if stage == renew_permissions.STAGE and plan.get("permission_renewal_approved") is not True:
        raise ValueError("Missing separate expired-permission renewal approval.")
    if stage == pilot_resolution.STAGE and plan.get("pilot_resolution_approved") is not True:
        raise ValueError("Missing separate renewed-pilot resolution approval.")
    if stage in amend_scoring.STAGES and plan.get("amendment_approved") is not True:
        raise ValueError("Missing separate amendment-stage approval.")
    if stage in canonical_scoring.STAGES and plan.get("canonical_approved") is not True:
        raise ValueError("Missing separate canonical-stage approval.")
    if stage == cached_completion.STAGE and plan.get("cached_completion_approved") is not True:
        raise ValueError("Missing separate cached-completion approval.")
    if stage in token_windows.policy.STAGES and plan.get("token_window_approved") is not True:
        raise ValueError("Missing separate token-window approval.")
    if stage not in (*MODEL_STAGES, *EVALUATION_STAGES, *amend_scoring.runtime.STAGES,
                     *canonical_scoring.runtime.STAGES, "window-validate", "window-test",
                     pilot_failure.NUMERIC, "inspect-failure") and plan.get("job_label") is not None:
        raise ValueError("Job labels require a reviewed model stage or failure inspection.")
    directory = job_directory(root, stage, plan.get("job_label"))
    if (manifest != directory / "submission.json"
            or plan.get("schema") != "openai-sufficiency-cluster-job-v1"
            or plan.get("status") not in ("submission_unconfirmed", "submitted")
            or plan.get("cloud_access") is not (stage != "prepare")
            or plan["launcher_sha256"] != file_hash(Path(__file__))
            or plan["script_sha256"] != file_hash(directory / "submit.sbatch")
            or plan["study_sha256"] != digest(signature(plan["source"]))):
        raise ValueError("Submission or source provenance changed; keep evidence and stop.")
    if stage == "inspect-storage" and plan.get("inspection_sha256") != file_hash(TASK / "cluster/inspect_storage.py"):
        raise ValueError("Storage inspection implementation changed after submission.")
    if stage == "inspect-failure":
        review = plan["failure_review"]
        if failure_review(root, external_path(review["failure_path"])) != review:
            raise ValueError("Queued failure evidence, approvals or inspection implementation changed.")
    if stage == "diagnose-smoke":
        review = plan["diagnostic_review"]
        if diagnostic_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued one-shot diagnostic review or implementation changed.")
    if stage == "resolve-smoke":
        review = plan["resolution_review"]
        if resolution_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued resolution review, diagnostic or implementation changed.")
    if stage == "continue-smoke":
        review = plan["continuation_review"]
        if continuation_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued continuation review, resolution or implementation changed.")
    if stage in EVALUATION_STAGES:
        review = plan["evaluation_review"]
        if evaluation_review(root, external_path(review["review_path"]), stage[5:], plan.get("job_label")) != review:
            raise ValueError("Queued evaluation review, stage or implementation changed.")
    if stage == VALIDATION_INSPECTION_STAGE:
        review = plan["validation_inspection_review"]
        if validation_inspection_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued validation inspection review or evidence changed.")
    if stage == VALIDATION_DIAGNOSTIC_STAGE:
        review = plan["validation_diagnostic_review"]
        if validation_diagnostic_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued validation diagnostic review or inspection changed.")
    if stage == validation_resolution.STAGE:
        review = plan["validation_resolution_review"]
        if validation_resolution.queued_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued validation resolution review or diagnostic changed.")
    if stage == "eval-report" and plan.get("validation_report_helper_sha256") != validation_resolution.implementation_hash():
        raise ValueError("Queued validation report helper changed.")
    if stage == "eval-report" and plan.get("pilot_report_helper_sha256") != pilot_resolution.implementation_hash():
        raise ValueError("Queued pilot report helper changed.")
    if stage in completion.STAGES:
        review = plan["completion_review"]
        if completion.queued_review(root, external_path(review["review_path"]), stage) != review:
            raise ValueError("Queued completion review or evidence changed.")
    if stage in pilot_failure.STAGES:
        review = plan["pilot_diagnostics_review"]
        if pilot_failure.queued_review(root, external_path(review["review_path"]), stage, plan.get("job_label")) != review:
            raise ValueError("Queued pilot diagnostic policy, evidence or helpers changed.")
    if stage == pilot_diagnostic.STAGE:
        review = plan["pilot_sample_review"]
        if pilot_diagnostic.queued_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued pilot sample review or inspection changed.")
    if stage == renew_permissions.STAGE:
        review = plan["permission_renewal_review"]
        if renew_permissions.queued_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued permission renewal review or historical evidence changed.")
    if stage == pilot_resolution.STAGE:
        review = plan["pilot_resolution_review"]
        if pilot_resolution.queued_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued pilot resolution review or renewal evidence changed.")
    if stage in amend_scoring.STAGES:
        review = plan["amendment_review"]
        if amend_scoring.queued_review(root, external_path(review["review_path"]), stage, plan.get("job_label")) != review:
            raise ValueError("Queued amendment review, policy or evidence changed.")
    if stage in canonical_scoring.STAGES:
        if stage in ("canonical-validate", "canonical-test") and (root / "token-window-policy.json").exists():
            raise ValueError("Installed token-window policy forbids an old long-running prediction job.")
        review = plan["canonical_review"]
        if canonical_scoring.queued_review(root, external_path(review["review_path"]), stage, plan.get("job_label")) != review:
            raise ValueError("Queued canonical review, policy or evidence changed.")
        if stage in canonical_scoring.runtime.STAGES and plan.get("runner_binding_sha256") != runner_binding.implementation_hash():
            raise ValueError("Queued runner binding changed.")
    if stage == cached_completion.STAGE:
        review = plan["cached_completion_review"]
        if cached_completion.queued_review(root, external_path(review["review_path"])) != review:
            raise ValueError("Queued cached-completion review or evidence changed.")
    if stage in token_windows.policy.STAGES:
        review = plan["token_window_review"]
        if token_windows.queued_review(root, external_path(review["review_path"]), stage, plan.get("job_label")) != review:
            raise ValueError("Queued token-window review or implementation changed.")
    if stage in MODEL_STAGES:
        review = plan["model_review"]
        if model_review(root, stage, review["approval_path"], signature(plan["source"])) != review:
            raise ValueError("Queued model/storage approval or prepared manifest changed.")
    job_id = os.environ.get("SLURM_JOB_ID", "")
    if not job_id.isdigit() or (plan.get("job_id") and plan["job_id"] != job_id):
        raise ValueError("Scheduled job identity differs from submission.")
    with exclusive_lock(Path.home() / ".local/state/master-openai/.submission.lock"):
        exclusive_json(directory / "worker.started", {"job_id": job_id})
    status_path = directory / "worker-status.json"
    status = {"status": "running", "job_id": job_id, "cloud_access": stage != "prepare"}
    write_json(status_path, status)
    try:
        if stage in token_windows.policy.STAGES:
            subprocess.run([
                sys.executable, "-u", str(TOKEN_WINDOW_TASK / "token_windows.py"), "execute",
                "--root", str(root), "--review", plan["token_window_review"]["review_path"],
                "--execute-approved-token-window",
            ], check=True)
            result = read_json(directory / "result.json")
            approved = read_json(plan["token_window_review"]["review_path"])
            renewal = stage == token_windows.policy.RENEW
            schema = "sufficiency-token-window-renewal-result-v1" if renewal else "sufficiency-token-window-result-v1"
            if (result.get("stage") != stage or result.get("schema") != schema
                    or result.get("review_sha256") != digest(approved)
                    or result.get("authorizes_continuation") is not False
                    or result.get("historical_reservations_released") is not False
                    or type(result.get("model_requests")) is not int
                    or not 0 <= result["model_requests"] <= approved["max_model_requests"]
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= approved["storage_request_limit"]
                    or {k: v for k, v in result.items() if k != "storage_requests_used"}
                    != read_json(directory / "local-result.json")):
                raise ValueError("Token window lacks a confirmed bounded result.")
            outcome = result.get("result", {})
            if not renewal and (type(outcome.get("paused")) is not bool
                                or type(outcome.get("batch_complete")) is not bool
                                or type(outcome.get("cell_complete")) is not bool
                                or outcome["paused"] == outcome["batch_complete"]
                                or (outcome["paused"] and outcome["cell_complete"])):
                raise ValueError("A pause cannot be reported as batch completion.")
            write_json(status_path, {**status, "status": "succeeded", "stage": stage,
                                    "paused": outcome.get("paused", False), "authorizes_continuation": False})
            print("TOKEN_WINDOW_COMPLETE; no local installation or next window automatically authorized.")
            return
        if stage == cached_completion.STAGE:
            subprocess.run([
                sys.executable, "-u", str(CACHED_COMPLETION_TASK / "cached_completion.py"), "execute",
                "--root", str(root), "--review", plan["cached_completion_review"]["review_path"],
                "--execute-approved-completion",
            ], check=True)
            result = read_json(directory / "result.json")
            approved = read_json(plan["cached_completion_review"]["review_path"])
            if (result.get("stage") != stage or result.get("schema") != "sufficiency-cached-validation-result-v1"
                    or result.get("review_sha256") != digest(approved) or result.get("model_calls") != 0
                    or result.get("cell_result") != approved["cell_result"] or result.get("batch") != approved["batch"]
                    or result.get("authorizes_continuation") is not False
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= 100
                    or {k: v for k, v in result.items() if k != "storage_requests_used"}
                    != read_json(directory / "local-result.json")):
                raise ValueError("Cached completion lacks a confirmed bounded result.")
            write_json(status_path, {**status, "status": "succeeded", "stage": stage,
                                    "authorizes_continuation": False})
            print("CACHED_COMPLETION_COMPLETE; local installation and continuation require separate approval.")
            return
        if stage in canonical_scoring.STAGES:
            scientific = stage in canonical_scoring.runtime.STAGES
            entrypoint = (CACHED_COMPLETION_TASK / "bound_scoring.py" if scientific
                          else CANONICAL_TASK / "canonical_scoring.py")
            subprocess.run([
                sys.executable, "-u", str(entrypoint), "execute",
                "--root", str(root), "--review", plan["canonical_review"]["review_path"],
                "--execute-approved-canonical",
                *(["--runner-binding-sha256", plan["runner_binding_sha256"]] if scientific else []),
            ], check=True)
            result = read_json(directory / "result.json")
            approved = read_json(plan["canonical_review"]["review_path"])
            activation = stage == canonical_scoring.activation.STAGE
            schema = "sufficiency-canonical-activation-result-v2" if activation else "sufficiency-canonical-job-result-v2"
            count, limit = result.get("model_calls" if activation else "model_requests"), 0 if activation else approved["max_model_requests"]
            if (result.get("stage") != stage or result.get("schema") != schema
                    or result.get("review_sha256") != digest(approved)
                    or type(count) is not int or not 0 <= count <= limit
                    or result.get("authorizes_continuation") is not False
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= approved["storage_request_limit"]
                    or {k: v for k, v in result.items() if k != "storage_requests_used"}
                    != read_json(directory / "local-result.json")):
                raise ValueError("Canonical stage lacks confirmed bounded result evidence.")
            if scientific and read_json(directory / "runner-binding.started") != {
                "review_sha256": digest(approved), "runner_binding_sha256": plan["runner_binding_sha256"],
                "original_runner_sha256": file_hash(runner_binding.ORIGINAL),
            }:
                raise ValueError("Canonical result lacks its exact runner binding.")
            write_json(status_path, {**status, "status": "succeeded", "stage": stage,
                                    "authorizes_continuation": False})
            print("CANONICAL_STAGE_COMPLETE; no subsequent stage authorized or submitted.")
            return
        if stage in amend_scoring.STAGES:
            subprocess.run([
                sys.executable, "-u", str(AMENDMENT_TASK / "amend_scoring.py"), "execute",
                "--root", str(root), "--review", plan["amendment_review"]["review_path"],
                "--execute-approved-amendment",
            ], check=True)
            result = read_json(directory / "result.json")
            approved = read_json(plan["amendment_review"]["review_path"])
            activation = stage == amend_scoring.amendment.STAGE
            schema = "sufficiency-amendment-result-v1" if activation else "sufficiency-amended-job-result-v1"
            count = result.get("model_calls" if activation else "model_requests")
            limit = 0 if activation else approved["max_model_requests"]
            if (result.get("stage") != stage or result.get("review_sha256") != digest(approved)
                    or result.get("schema") != schema or type(count) is not int or not 0 <= count <= limit
                    or result.get("authorizes_continuation") is not False
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= approved["storage_request_limit"]
                    or {k: v for k, v in result.items() if k != "storage_requests_used"}
                    != read_json(directory / "local-result.json")):
                raise ValueError("Amendment stage lacks confirmed bounded result evidence.")
            write_json(status_path, {**status, "status": "succeeded", "stage": stage,
                                    "authorizes_continuation": False})
            print("AMENDMENT_STAGE_COMPLETE; no subsequent stage authorized or submitted.")
            return
        if stage == pilot_resolution.STAGE:
            subprocess.run([
                sys.executable, "-u", str(PILOT_RESOLUTION_TASK / "pilot_resolution.py"), "resolve",
                "--root", str(root), "--review", plan["pilot_resolution_review"]["review_path"],
                "--execute-approved-pilot-resolution",
            ], check=True)
            result = read_json(directory / "resolution.json")
            approved = read_json(plan["pilot_resolution_review"]["review_path"])
            if (result.get("schema") != "sufficiency-renewed-pilot-resolution-v1"
                    or result.get("stage") != stage or result.get("review_sha256") != digest(approved)
                    or result.get("captured") != approved["captured"]
                    or result.get("diagnostic_sha256") != approved["diagnostic_sha256"]
                    or result.get("accounting") != approved["accounting"]
                    or result.get("resolved") is not True or result.get("breached") is not False
                    or result.get("pending_retained") is not False
                    or result.get("study_response_accepted") is not True
                    or result.get("authorizes_continuation") is not False
                    or type(result.get("model_calls")) is not int or result["model_calls"] != 0
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= 100
                    or {k: v for k, v in result.items() if k != "storage_requests_used"}
                    != read_json(directory / "local-resolution.json")):
                raise ValueError("Pilot resolution did not produce confirmed bounded acceptance evidence.")
            write_json(status_path, {**status, "status": "succeeded", "stage": stage, "resolved": True,
                                    "model_calls": 0, "pending_retained": False, "study_response_accepted": True,
                                    "authorizes_continuation": False, "full_scope_check": result["full_scope_check"]})
            print("PILOT_RESOLUTION_COMPLETE; continuation requires separate approval.")
            return
        if stage == renew_permissions.STAGE:
            subprocess.run([
                sys.executable, "-u", str(PERMISSION_RENEWAL_TASK / "renew_permissions.py"), "execute",
                "--root", str(root), "--review", plan["permission_renewal_review"]["review_path"],
                "--execute-approved-permission-renewal",
            ], check=True)
            result = read_json(directory / "result.json")
            approved = read_json(plan["permission_renewal_review"]["review_path"])
            if (result.get("schema") != "sufficiency-pending-permission-renewal-v1"
                    or result.get("stage") != stage or result.get("review_sha256") != digest(approved)
                    or type(result.get("model_calls")) is not int or result["model_calls"] != 0
                    or result.get("pending_retained") is not True
                    or result.get("study_response_accepted") is not False
                    or result.get("authorizes_continuation") is not False
                    or result.get("local_approvals_installed") is not False
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= 100):
                raise ValueError("Renewal did not produce confirmed pending-preserving evidence.")
            write_json(status_path, {**status, "status": "succeeded", "stage": stage,
                                    "model_calls": 0, "pending_retained": True,
                                    "local_approvals_installed": False, "authorizes_continuation": False})
            print("PERMISSIONS_RENEWED; local installation and resolution remain separately reviewed.")
            return
        if stage == pilot_diagnostic.STAGE:
            subprocess.run([
                sys.executable, "-u", str(PILOT_SAMPLE_TASK / "pilot_diagnostic.py"), "execute",
                "--root", str(root), "--review", plan["pilot_sample_review"]["review_path"],
                "--execute-approved-pilot-sample",
            ], check=True)
            result = read_json(directory / "diagnostic.json")
            approved = read_json(plan["pilot_sample_review"]["review_path"])
            if (result.get("schema") != "sufficiency-pilot-retry-diagnostic-v1"
                    or result.get("stage") != stage
                    or result.get("captured", {}).get("review_sha256") != digest(approved)
                    or type(result.get("model_requests")) is not int or not 0 <= result["model_requests"] <= 1
                    or result.get("diagnostic_only") is not True or result.get("pending_retained") is not True
                    or result.get("study_response_accepted") is not False
                    or result.get("authorizes_continuation") is not False or result.get("capacity_expanded") is not False
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= 100):
                raise ValueError("Pilot sample did not produce bounded diagnostic-only evidence.")
            write_json(status_path, {**status, "status": "succeeded", "stage": stage,
                                    "scorable_response": result["scorable_response"],
                                    "model_requests": result["model_requests"], "pending_retained": True,
                                    "study_response_accepted": False, "authorizes_continuation": False,
                                    "capacity_expanded": False})
            print("PILOT_SAMPLE_RECORDED; no study replacement or continuation authorized.")
            return
        if stage in pilot_failure.STAGES:
            subprocess.run([
                sys.executable, "-u", str(PILOT_DIAGNOSTICS_TASK / "pilot_failure.py"), "execute",
                "--root", str(root), "--review", plan["pilot_diagnostics_review"]["review_path"],
                "--execute-approved-pilot-diagnostics",
            ], check=True)
            result = read_json(directory / "result.json")
            approved = read_json(plan["pilot_diagnostics_review"]["review_path"])
            limit = (approved["storage_request_limit"] if stage == pilot_failure.INSPECT
                     else approved["evaluation"]["storage_request_limit"])
            schema = ("sufficiency-pilot-retry-inspection-v1" if stage == pilot_failure.INSPECT
                      else "sufficiency-numeric-evaluation-result-v1")
            if (result.get("schema") != schema or result.get("stage") != stage
                    or result.get("review_sha256") != digest(approved)
                    or result.get("authorizes_continuation") is not False
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= limit):
                raise ValueError("Pilot diagnostics did not produce bounded reviewed evidence.")
            if stage == pilot_failure.INSPECT:
                if (type(result.get("model_calls")) is not int or result["model_calls"] != 0
                        or result.get("pending_retained") is not True
                        or result.get("pending_matches_failure") is not True
                        or result.get("context") != approved["context"]):
                    raise ValueError("Inspection did not retain the exact failed operation.")
                details = {"model_calls": 0, "pending_retained": True}
            else:
                if (result.get("job_label") != plan["job_label"]
                        or result.get("numeric_capture_enabled") is not True
                        or type(result.get("model_requests")) is not int
                        or not 0 <= result["model_requests"] <= approved["evaluation"]["max_model_requests"]):
                    raise ValueError("Numeric evaluation exceeded its reviewed scope.")
                details = {"model_requests": result["model_requests"], "result": result["result"]}
            write_json(status_path, {**status, "status": "succeeded", "stage": stage,
                                    "authorizes_continuation": False, **details})
            print("PILOT_DIAGNOSTICS_FINISHED; no next stage is authorized.")
            return
        if stage in completion.STAGES:
            subprocess.run([
                sys.executable, "-u", str(COMPLETION_TASK / "completion.py"), "execute",
                "--root", str(root), "--review", plan["completion_review"]["review_path"],
                "--execute-approved-completion",
            ], check=True)
            result = read_json(directory / "result.json")
            approved = read_json(plan["completion_review"]["review_path"])
            schema = ("sufficiency-session-renewal-result-v1" if stage == "renew-sessions"
                      else "sufficiency-remaining-preflight-result-v1")
            if (result.get("schema") != schema or result.get("stage") != stage
                    or result.get("review_sha256") != digest(approved)
                    or type(result.get("model_predictions")) is not int or result["model_predictions"] != 0
                    or result.get("authorizes_continuation") is not False
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= approved["storage_request_limit"]
                    or (stage == "remaining-preflight" and result.get("authorized_scope") != "full")
                    or (stage == "renew-sessions" and result.get("local_approval_installed") is not False)):
                raise ValueError("Completion stage did not produce bounded reviewed evidence.")
            write_json(status_path, {**status, "status": "succeeded", "stage": stage,
                                    "model_predictions": 0, "authorizes_continuation": False})
            print("COMPLETION_STAGE_FINISHED; review result before any next job.")
            return
        if stage == validation_resolution.STAGE:
            subprocess.run([
                sys.executable, "-u", str(VALIDATION_RESOLUTION_TASK / "validation_resolution.py"), "resolve",
                "--root", str(root), "--review", plan["validation_resolution_review"]["review_path"],
                "--execute-approved-validation-resolution",
            ], check=True)
            result = read_json(directory / "resolution.json")
            approved = read_json(plan["validation_resolution_review"]["review_path"])
            if (result.get("schema") != "sufficiency-validation-resolution-v1"
                    or result.get("review_sha256") != digest(approved)
                    or result.get("resolved") is not True or result.get("breached") is not False
                    or result.get("pending_retained") is not False or result.get("study_response_accepted") is not True
                    or result.get("authorizes_continuation") is not False
                    or type(result.get("model_calls")) is not int or result["model_calls"] != 0
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= 100):
                raise ValueError("Validation resolution did not produce bounded Storage-only evidence.")
            write_json(status_path, {**status, "status": "succeeded", "resolved": True, "model_calls": 0,
                                    "pending_retained": False, "study_response_accepted": True,
                                    "authorizes_continuation": False, "full_scope_check": result["full_scope_check"]})
            print("VALIDATION_RESOLUTION_COMPLETE; continuation requires separate approval.")
            return
        if stage == VALIDATION_DIAGNOSTIC_STAGE:
            subprocess.run([
                sys.executable, "-u", str(VALIDATION_DIAGNOSTIC_TASK / "validation_diagnostic.py"), "diagnose",
                "--root", str(root), "--review", plan["validation_diagnostic_review"]["review_path"],
                "--execute-approved-validation-diagnostic",
            ], check=True)
            result = read_json(directory / "diagnostic.json")
            approved = read_json(plan["validation_diagnostic_review"]["review_path"])
            if (result.get("schema") != "sufficiency-validation-diagnostic-v1"
                    or result.get("captured", {}).get("review_sha256") != digest(approved)
                    or type(result.get("model_requests")) is not int or not 0 <= result["model_requests"] <= 1
                    or result.get("diagnostic_only") is not True or result.get("pending_retained") is not True
                    or result.get("study_response_accepted") is not False
                    or result.get("authorizes_continuation") is not False
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= 100):
                raise ValueError("Validation diagnostic did not produce bounded diagnostic-only evidence.")
            write_json(status_path, {**status, "status": "succeeded", "diagnostic_recorded": True,
                                    "scorable_response": result["scorable_response"],
                                    "model_requests": result["model_requests"], "pending_retained": True,
                                    "study_response_accepted": False, "authorizes_continuation": False})
            print("VALIDATION_DIAGNOSTIC_RECORDED; no study response accepted or continuation authorized.")
            return
        if stage == VALIDATION_INSPECTION_STAGE:
            subprocess.run([
                sys.executable, "-u", str(VALIDATION_INSPECTION_TASK / "inspect_validation.py"), "execute",
                "--root", str(root), "--review", plan["validation_inspection_review"]["review_path"],
                "--execute-approved-validation-inspection",
            ], check=True)
            result = read_json(directory / "inspection.json")
            approved = read_json(plan["validation_inspection_review"]["review_path"])
            if (result.get("schema") != "sufficiency-validation-inspection-v1"
                    or result.get("review_sha256") != digest(approved)
                    or type(result.get("model_calls")) is not int or result["model_calls"] != 0
                    or result.get("authorizes_continuation") is not False
                    or result.get("pending_matches_failure") is not True
                    or result.get("preceding_operation_succeeded") is not True
                    or type(result.get("inspection_requests_used")) is not int
                    or not 0 <= result["inspection_requests_used"] <= 100):
                raise ValueError("Validation inspection did not produce bounded snapshot evidence.")
            write_json(status_path, {**status, "status": "succeeded", "model_calls": 0,
                                    "inspection_requests_used": result["inspection_requests_used"],
                                    "authorizes_continuation": False})
            print("VALIDATION_INSPECTION_COMPLETE; no inference or continuation authorized.")
            return
        if stage in EVALUATION_STAGES:
            subprocess.run([
                sys.executable, "-u", str(EVALUATION_TASK / "evaluation.py"), "execute",
                "--root", str(root), "--review", plan["evaluation_review"]["review_path"],
                "--execute-approved-evaluation",
            ], check=True)
            result = read_json(directory / "result.json")
            approved = read_json(plan["evaluation_review"]["review_path"])
            if (result.get("schema") != "sufficiency-evaluation-job-result-v1"
                    or result.get("stage") != stage[5:] or result.get("job_label") != plan["job_label"]
                    or result.get("review_sha256") != digest(approved)
                    or result.get("authorizes_next_job") is not False
                    or type(result.get("model_requests")) is not int
                    or not 0 <= result["model_requests"] <= approved["max_model_requests"]
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= approved["storage_request_limit"]):
                raise ValueError("Evaluation did not produce bounded stage evidence.")
            if stage == "eval-report":
                validation_resolution.annotate_report(root)
                pilot_resolution.annotate_report(root)
            write_json(status_path, {**status, "status": "succeeded", "stage": stage[5:],
                                    "result": result["result"], "model_requests": result["model_requests"],
                                    "authorizes_next_job": False})
            print("EVALUATION_JOB_COMPLETE; next job requires separate approval.")
            return
        if stage == "continue-smoke":
            subprocess.run([
                sys.executable, "-u", str(CONTINUATION_TASK / "continuation.py"), "continue",
                "--root", str(root), "--review", plan["continuation_review"]["review_path"],
                "--execute-approved-continuation",
            ], check=True)
            result = read_json(directory / "continuation.json")
            if (result.get("schema") != "sufficiency-smoke-continuation-v1"
                    or result.get("smoke_complete") is not True
                    or result.get("resolved_sample_reused") is not True
                    or result.get("new_predictions") != 21
                    or result.get("authorizes_validation") is not False
                    or type(result.get("model_requests")) is not int or not 21 <= result["model_requests"] <= 63
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= 3640):
                raise ValueError("Continuation did not produce complete bounded smoke evidence.")
            write_json(status_path, {**status, "status": "succeeded", "smoke_complete": True,
                                    "model_requests": result["model_requests"], "authorizes_validation": False})
            print("SMOKE_COMPLETE; validation requires separate approval.")
            return
        if stage == "resolve-smoke":
            subprocess.run([
                sys.executable, "-u", str(RESOLUTION_TASK / "resolution.py"), "resolve",
                "--root", str(root), "--review", plan["resolution_review"]["review_path"],
                "--execute-approved-resolution",
            ], check=True)
            result = read_json(directory / "resolution.json")
            if (result.get("schema") != "sufficiency-smoke-resolution-v1"
                    or result.get("resolved") is not True or result.get("breached") is not False
                    or result.get("pending_retained") is not False
                    or result.get("completes_smoke") is not False
                    or result.get("authorizes_continuation") is not False
                    or result.get("captured", {}).get("attempt") != 2
                    or type(result.get("model_calls")) is not int or result["model_calls"] != 0
                    or type(result.get("storage_requests_used")) is not int
                    or not 0 <= result["storage_requests_used"] <= 100):
                raise ValueError("Resolution did not produce bounded Storage-only evidence.")
            write_json(status_path, {**status, "status": "succeeded", "resolved": True,
                                    "model_calls": 0, "completes_smoke": False,
                                    "authorizes_continuation": False})
            print("DIAGNOSTIC_RESOLVED; no smoke continuation authorized.")
            return
        if stage == "diagnose-smoke":
            subprocess.run([
                sys.executable, "-u", str(FAILURE_TASK / "one_shot.py"), "diagnose",
                "--root", str(root), "--review", plan["diagnostic_review"]["review_path"],
                "--execute-approved-diagnostic",
            ], check=True)
            result = read_json(directory / "diagnostic.json")
            if (result.get("schema") != "sufficiency-one-shot-diagnostic-v1"
                    or result.get("pending_retained") is not True
                    or result.get("completes_smoke") is not False
                    or result.get("authorizes_continuation") is not False
                    or result.get("captured", {}).get("attempt") != 2
                    or result.get("model_requests") not in (0, 1)
                    or not 0 <= result["storage_requests_used"] <= 100):
                raise ValueError("Diagnostic did not produce bounded one-shot evidence.")
            write_json(status_path, {**status, "status": "succeeded", "diagnostic_recorded": True,
                                    "scorable_response": result["scorable_response"],
                                    "pending_retained": True, "completes_smoke": False})
            print("DIAGNOSTIC_RECORDED; pending retained, no continuation authorized.")
            return
        if stage == "inspect-failure":
            command = [
                sys.executable, "-u", str(FAILURE_TASK / "inspect_failure.py"),
                "--root", str(root), "--failure", plan["failure_review"]["failure_path"],
                "--execute-approved-inspection",
            ]
            if plan.get("job_label") is not None:
                command += ["--job-label", plan["job_label"]]
            subprocess.run(command, check=True)
            result = read_json(directory / "inspection.json")
            if (result.get("schema") != "sufficiency-failure-inspection-v1"
                    or result.get("authorizes_inference") is not False
                    or result.get("model_calls") != 0
                    or result.get("inspection_request_limit") != 100
                    or not 0 <= result["inspection_requests_used"] <= 100):
                raise ValueError("Failure inspection did not produce bounded storage-only evidence.")
            write_json(status_path, {**status, "status": "succeeded", "inspected": True})
            print("FAILURE_INSPECTION_COMPLETE; pending state retained, no inference authorized.")
            return
        if stage == "inspect-storage":
            output = directory / "inspection.json"
            subprocess.run([
                sys.executable, "-u", str(TASK / "cluster/inspect_storage.py"),
                "--root", str(root), "--output", str(output), "--execute-approved-inspection",
            ], check=True)
            result = read_json(output)
            if (result.get("schema") != "sufficiency-storage-inspection-v1"
                    or result.get("authorizes_inference") is not False
                    or result.get("model_calls") != 0
                    or result.get("inspection_request_limit") != 100
                    or not 0 <= result["inspection_requests_used"] <= 100):
                raise ValueError("Inspection did not produce the expected bounded storage-only result.")
            write_json(status_path, {**status, "status": "succeeded", "inspected": True})
            print("STORAGE_INSPECTION_COMPLETE; no inference authorized.")
            return
        if stage in MODEL_STAGES:
            command = [
                sys.executable, "-u", str(TASK / "run_experiment.py"), stage,
                "--storage", plan["storage"], "--run-id", plan["run_id"], "--execute-approved-stage",
            ]
            if stage == "preflight":
                command += ["--approval", plan["model_review"]["approval_path"]]
            subprocess.run(command, check=True)
            result = read_json(root / "status" / f"{stage}.json")
            if result.get("status") != "succeeded" or not isinstance(result.get("result"), dict):
                raise ValueError("Model stage did not produce successful status evidence.")
            write_json(directory / "result.json", result)
            write_json(status_path, {**status, "status": "succeeded", "stage": stage, "result": result["result"]})
            print(f"APPROVED_STAGE_COMPLETE: {stage}; no subsequent stage submitted.")
            return
        subprocess.run([
            sys.executable, "-u", str(TASK / "run_experiment.py"), "prepare",
            "--storage", plan["storage"], "--run-id", plan["run_id"],
            "--source-run", plan["source"],
        ], check=True)
        if (digest(read_json(root / "study.json")) != plan["study_sha256"]
                or not (root / "prepared.json").is_file()
                or not (root / "approval.template.json").is_file()):
            raise ValueError("Preparation did not produce the expected study and approval template.")
        write_json(status_path, {**status, "status": "succeeded", "prepared": True})
        print("OFFLINE_PREPARATION_COMPLETE; Azure execution still requires separate approvals.")
    except Exception as error:
        write_json(status_path, {**status, "status": "failed", "error_type": type(error).__name__})
        raise


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=STAGES, default="prepare")
    parser.add_argument("--storage", default=str(Path.home() / "master-openai"))
    parser.add_argument("--run-id", default="openai-sufficiency-04")
    parser.add_argument("--source-run", type=Path)
    parser.add_argument("--partition", default="main")
    parser.add_argument("--time", default="04:00:00")
    parser.add_argument("--mail-user", default="yakovelm@post.bgu.ac.il")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--execute-approved-inspection", action="store_true")
    parser.add_argument("--failure", type=Path, help="Saved failure evidence, for inspect-failure only.")
    parser.add_argument("--execute-approved-stage", action="store_true")
    parser.add_argument("--execute-approved-diagnostic", action="store_true")
    parser.add_argument("--review", type=Path, help="Separate private one-shot diagnostic review.")
    parser.add_argument("--execute-approved-resolution", action="store_true")
    parser.add_argument("--resolution-review", type=Path, help="Separate private Storage-only resolution review.")
    parser.add_argument("--execute-approved-continuation", action="store_true")
    parser.add_argument("--continuation-review", type=Path, help="Separate private remaining-smoke review.")
    parser.add_argument("--execute-approved-evaluation", action="store_true")
    parser.add_argument("--evaluation-review", type=Path, help="Private bounded evaluation-job review.")
    parser.add_argument("--validation-inspection-review", type=Path, help="Private validation-failure inspection review.")
    parser.add_argument("--execute-approved-validation-inspection", action="store_true")
    parser.add_argument("--validation-diagnostic-review", type=Path, help="Private one-shot validation diagnostic review.")
    parser.add_argument("--execute-approved-validation-diagnostic", action="store_true")
    parser.add_argument("--validation-resolution-review", type=Path, help="Private recorded validation response policy.")
    parser.add_argument("--execute-approved-validation-resolution", action="store_true")
    parser.add_argument("--completion-review", type=Path, help="Private session-only renewal or remaining-preflight review.")
    parser.add_argument("--execute-approved-completion", action="store_true")
    parser.add_argument("--pilot-diagnostics-review", type=Path, help="Separate failed-pilot inspection or numeric batch review.")
    parser.add_argument("--execute-approved-pilot-diagnostics", action="store_true")
    parser.add_argument("--pilot-sample-review", type=Path, help="Separate one-sample pilot diagnostic review.")
    parser.add_argument("--execute-approved-pilot-sample", action="store_true")
    parser.add_argument("--permission-renewal-review", type=Path, help="Fresh pending-preserving permission renewal review.")
    parser.add_argument("--execute-approved-permission-renewal", action="store_true")
    parser.add_argument("--pilot-resolution-review", type=Path, help="Recorded pilot diagnostic resolution review.")
    parser.add_argument("--execute-approved-pilot-resolution", action="store_true")
    parser.add_argument("--amendment-review", type=Path, help="Separate experimental amendment or amended-stage review.")
    parser.add_argument("--execute-approved-amendment", action="store_true")
    parser.add_argument("--canonical-review", type=Path, help="Separate canonical scoring activation or stage review.")
    parser.add_argument("--execute-approved-canonical", action="store_true")
    parser.add_argument("--cached-completion-review", type=Path, help="Separate zero-model cached-cell completion review.")
    parser.add_argument("--execute-approved-cached-completion", action="store_true")
    parser.add_argument("--token-window-review", type=Path, help="Separate token-window renewal or execution review.")
    parser.add_argument("--execute-approved-token-window", action="store_true")
    parser.add_argument("--approval", type=Path, help="Private model approval, for preflight only.")
    parser.add_argument("--job-label", help="Unique label for a separately reviewed model-stage invocation.")
    parser.add_argument("--execute", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.execute:
        run_job(args.execute)
    else:
        if args.stage in token_windows.policy.STAGES:
            if not args.token_window_review or (not args.execute_approved_token_window and not args.dry_run):
                parser.error("Token-window stages require their own review and consent.")
            if (args.stage != token_windows.policy.RENEW) != (args.job_label is not None):
                parser.error("Only prediction windows require a new label.")
        elif args.token_window_review or args.execute_approved_token_window:
            parser.error("Token-window consent cannot authorize another stage.")
        if args.stage == cached_completion.STAGE:
            if (not args.cached_completion_review or args.job_label
                    or (not args.execute_approved_cached_completion and not args.dry_run)):
                parser.error("Cached completion needs its own review/consent and no label.")
        elif args.cached_completion_review or args.execute_approved_cached_completion:
            parser.error("Cached-completion consent cannot authorize another stage.")
        if args.stage in canonical_scoring.STAGES:
            if not args.canonical_review or (not args.execute_approved_canonical and not args.dry_run):
                parser.error("Canonical stage needs its own fresh review and consent.")
            if (args.stage in canonical_scoring.runtime.STAGES) != (args.job_label is not None):
                parser.error("Only canonical scientific stages require a label.")
        elif args.canonical_review or args.execute_approved_canonical:
            parser.error("Canonical consent cannot authorize another stage.")
        if args.stage in amend_scoring.STAGES:
            if not args.amendment_review or (not args.execute_approved_amendment and not args.dry_run):
                parser.error("Amendment stage needs its own fresh review and consent.")
            if (args.stage in amend_scoring.runtime.STAGES) != (args.job_label is not None):
                parser.error("Only amended scientific stages require a job label.")
        elif args.amendment_review or args.execute_approved_amendment:
            parser.error("Amendment consent cannot authorize a different stage.")
        if args.stage == pilot_resolution.STAGE:
            if not args.pilot_resolution_review or (not args.execute_approved_pilot_resolution and not args.dry_run):
                parser.error("Pilot resolution needs its own review and explicit consent.")
        elif args.pilot_resolution_review or args.execute_approved_pilot_resolution:
            parser.error("Pilot resolution review/consent is only for resolve-pilot-retry.")
        if args.stage == renew_permissions.STAGE:
            if not args.permission_renewal_review or (not args.execute_approved_permission_renewal and not args.dry_run):
                parser.error("Permission renewal needs its own fresh review and explicit consent.")
        elif args.permission_renewal_review or args.execute_approved_permission_renewal:
            parser.error("Permission renewal review/consent is only for renew-expired-permissions.")
        if args.stage == pilot_diagnostic.STAGE:
            if not args.pilot_sample_review or (not args.execute_approved_pilot_sample and not args.dry_run):
                parser.error("Pilot sample needs its separate review and explicit one-call consent.")
        elif args.pilot_sample_review or args.execute_approved_pilot_sample:
            parser.error("Pilot sample review/consent is only for diagnose-pilot-retry.")
        if args.stage in pilot_failure.STAGES:
            if not args.pilot_diagnostics_review or (not args.execute_approved_pilot_diagnostics and not args.dry_run):
                parser.error("Pilot diagnostics needs its separate review and explicit consent.")
            if (args.stage == pilot_failure.NUMERIC) != (args.job_label is not None):
                parser.error("Only numeric-validate requires a pilot diagnostics job label.")
        elif args.pilot_diagnostics_review or args.execute_approved_pilot_diagnostics:
            parser.error("Pilot diagnostics consent cannot authorize another stage.")
        if args.stage in completion.STAGES:
            if not args.completion_review or (not args.execute_approved_completion and not args.dry_run):
                parser.error("Completion stage needs its own review and explicit execution consent.")
        elif args.completion_review or args.execute_approved_completion:
            parser.error("Completion review/consent is only for completion stages.")
        if args.stage == validation_resolution.STAGE:
            if not args.validation_resolution_review or (
                not args.execute_approved_validation_resolution and not args.dry_run
            ):
                parser.error("Validation resolution needs its own review and explicit execution consent.")
        elif args.validation_resolution_review or args.execute_approved_validation_resolution:
            parser.error("Validation resolution review/consent is only for resolve-validation.")
        if args.stage == VALIDATION_DIAGNOSTIC_STAGE:
            if not args.validation_diagnostic_review or (
                not args.execute_approved_validation_diagnostic and not args.dry_run
            ):
                parser.error("Validation diagnostic needs its own review and explicit single-call consent.")
        elif args.validation_diagnostic_review or args.execute_approved_validation_diagnostic:
            parser.error("Validation diagnostic review/consent is only for diagnose-validation.")
        if args.stage == VALIDATION_INSPECTION_STAGE:
            if not args.validation_inspection_review or (
                not args.execute_approved_validation_inspection and not args.dry_run
            ):
                parser.error("Validation inspection needs its own review and explicit execution consent.")
        elif args.validation_inspection_review or args.execute_approved_validation_inspection:
            parser.error("Validation inspection review/consent is only for inspect-validation-failure.")
        if args.stage in EVALUATION_STAGES:
            if not args.evaluation_review or not args.job_label or (
                not args.execute_approved_evaluation and not args.dry_run
            ):
                parser.error("Evaluation needs --evaluation-review, --job-label and --execute-approved-evaluation.")
        elif args.evaluation_review or args.execute_approved_evaluation:
            parser.error("Evaluation review/consent is only for eval-* stages.")
        if args.stage == "continue-smoke":
            if not args.continuation_review or (not args.execute_approved_continuation and not args.dry_run):
                parser.error("Continuation requires --continuation-review and --execute-approved-continuation.")
        elif args.continuation_review or args.execute_approved_continuation:
            parser.error("Continuation review/consent is only for continue-smoke.")
        if args.stage == "resolve-smoke":
            if not args.resolution_review or (not args.execute_approved_resolution and not args.dry_run):
                parser.error("Resolution requires --resolution-review and --execute-approved-resolution.")
        elif args.resolution_review or args.execute_approved_resolution:
            parser.error("Resolution review/consent is only for resolve-smoke.")
        if args.stage == "diagnose-smoke":
            if not args.review or (not args.execute_approved_diagnostic and not args.dry_run):
                parser.error("Diagnostic requires --review and separate --execute-approved-diagnostic.")
        elif args.review or args.execute_approved_diagnostic:
            parser.error("One-shot review/consent is only for diagnose-smoke.")
        if (args.stage == "inspect-failure") != (args.failure is not None):
            parser.error("Supply --failure for inspect-failure only.")
        if args.stage in MODEL_STAGES:
            if not args.execute_approved_stage and not args.dry_run:
                parser.error("Model stages need explicit --execute-approved-stage.")
            if (args.stage == "preflight") != (args.approval is not None):
                parser.error("Supply --approval for preflight only.")
        elif args.execute_approved_stage or args.approval or (
            args.job_label is not None and args.stage not in (*EVALUATION_STAGES, *amend_scoring.runtime.STAGES,
                                                            *canonical_scoring.runtime.STAGES, "window-validate", "window-test",
                                                            pilot_failure.NUMERIC, "inspect-failure")
        ):
            parser.error("Model-stage flags cannot be used for preparation or storage inspection.")
        if args.stage in INSPECTION_STAGES and not args.execute_approved_inspection and not args.dry_run:
            parser.error("Storage inspection needs explicit --execute-approved-inspection.")
        if args.stage not in INSPECTION_STAGES and args.execute_approved_inspection:
            parser.error("Only storage inspection can use storage-inspection approval.")
        submit(args)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        detail = str(error) if isinstance(error, (ValueError, FileNotFoundError)) else type(error).__name__
        print("LAUNCHER STOPPED: " + detail + "; keep saved evidence.", file=sys.stderr)
        raise SystemExit(1) from None
