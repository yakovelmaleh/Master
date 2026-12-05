"""Offline operational windows; logical batches, scoring and money are unchanged."""

import copy
import math
from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "finish-openai-sufficiency-validation"))
import runner_binding

canonical = runner_binding.canonical_scoring
runtime, scoring = canonical.runtime, canonical.policy
evaluation, previous = runtime.evaluation, scoring.previous
from cloud_control import ControlError
from protocol import digest, external_path, file_hash, read_json

RENEW = "renew-token-windows"
STAGES = (RENEW, "window-validate", "window-test")
POLICY = {
    "schema": "sufficiency-token-windows-v1",
    "max_predictions_per_window": 96,
    "extra_windows_per_batch": 1,
    "minimum_startup_seconds": 1800,
    "new_row_tail_seconds": 900,
    "dispatch_tail_seconds": 600,
    "completion_tail_seconds": 300,
    "maximum_window_seconds": 2400,
    "refresh_under_lease": False,
    "logical_batches_unchanged": True,
}
CHECKS = (
    "workers_stopped_and_prior_failure_reviewed",
    "authoritative_cached_results_only_no_resampling",
    "token_windows_may_pause_without_cell_completion",
    "full_scope_session_and_request_schedule_reviewed",
    "unchanged_money_request_caps_rates_retention_and_credit_protection",
    "all_history_and_reservations_retained",
    "no_automatic_new_window_or_next_stage",
)


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def window_limit(batch):
    return 1000 + 2 * batch["rows"] + 124 * min(POLICY["max_predictions_per_window"], batch["rows"])


def window_count(batch):
    return math.ceil(batch["rows"] / POLICY["max_predictions_per_window"]) + POLICY["extra_windows_per_batch"]


def schedule(root):
    config = evaluation.frozen_study(root)
    prepared = read_json(root / "prepared.json")
    # Deliberately do not deduct local captures or even completed pilot cells.
    limits = [window_limit(b) for b in previous.batches(prepared, config) for _ in range(window_count(b))]
    limits += [previous.control_requests(s, prepared, config) for s in ("preflight", "seal", "report")]
    return {"requests": sum(limits), "sessions": len(limits), "max_session_requests": max(limits)}


def manifest(root):
    return {"schema": POLICY["schema"], "policy": POLICY, "implementation_sha256": implementation_hash(),
            "scoring_amendment_sha256": digest(runtime.installed(root)),
            "runner_binding_sha256": runner_binding.implementation_hash(),
            "study_sha256": digest(read_json(root / "study.json")),
            "prepared_sha256": file_hash(root / "prepared.json"), "schedule": schedule(root)}


def historical(root, path):
    old = read_json(path)
    if old["stage"] != "canonical-validate":
        raise ControlError("A historical canonical validation failure is required.")
    expected = runtime.template(root, old["stage"], old["evaluation"]["job_label"], old["batch"])
    editable = {"expires_at", "remaining_credit_usd", "execution_approved", "checks"}
    if (old["canonical_policy_approved"] is not True
            or set(old) != set(expected)
            or any(old[k] != v for k, v in expected.items() if k not in ("evaluation", "canonical_policy_approved"))
            or set(old["evaluation"]) != set(expected["evaluation"])
            or any(old["evaluation"][k] != v for k, v in expected["evaluation"].items() if k not in editable)
            or old["evaluation"]["execution_approved"] is not True
            or old["evaluation"]["checks"] != {k: True for k in evaluation.CHECKS}):
        raise ControlError("Historical job identity changed; expired consent is evidence only.")
    directory = root / "jobs" / (old["stage"] + "-" + old["evaluation"]["job_label"])
    status, submission = read_json(directory / "worker-status.json"), read_json(directory / "submission.json")
    job = status.get("job_id")
    if (type(job) is not str or not job.isdigit() or status.get("status") != "failed"
            or status.get("error_type") != "CalledProcessError"
            or submission.get("job_id") != job or submission.get("stage") != old["stage"]
            or submission.get("job_label") != old["evaluation"]["job_label"]
            or submission.get("canonical_approved") is not True or submission.get("status") != "submitted"
            or submission.get("study_sha256") != old["evaluation"]["study_sha256"]
            or submission.get("canonical_review") != {
                "review_path": str(path), "review_sha256": file_hash(path),
                "implementation_sha256": scoring.implementation_hash()}
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or read_json(directory / "worker.started") != {"job_id": job}
            or read_json(directory / "canonical.started") != {"review_sha256": digest(old)}
            or read_json(directory / "runner-binding.started") != {
                "review_sha256": digest(old), "runner_binding_sha256": runner_binding.implementation_hash(),
                "original_runner_sha256": file_hash(runner_binding.ORIGINAL)}
            or read_json(directory / "failure.json") != {
                "error_type": "ControlError", "cloud_access_may_have_occurred": True}
            or any((directory / n).exists() for n in (
                "result.json", "local-result.json", "canonical-policy-failure.json", "failure-diagnostic.json"))):
        raise ControlError("Exact failed token-window predecessor is required.")
    log = directory / f"slurm-{job}.err"
    if log.stat().st_size > 1000000:
        raise ControlError("Unexpected saved traceback size.")
    text = log.read_text()
    if ("Prepared token missing or expiring; stop without refreshing." not in text
            or "inspection_auth.py" not in text):
        raise ControlError("Saved failure is not the supported cached-token guard.")
    paths = [path, log, *[directory / n for n in (
        "submission.json", "submit.sbatch", "worker-status.json", "worker.started",
        "canonical.started", "runner-binding.started", "failure.json")]]
    return old, {str(p): file_hash(p) for p in paths}


def template(root, stage, label=None, batch=None, failed_path=None):
    if stage not in STAGES:
        raise ControlError("Unsupported token-window stage.")
    base_stage = "test" if stage == "window-test" else "validate"
    data = evaluation.inputs(root, base_stage)
    result = {"schema": "sufficiency-token-window-review-v1", "stage": stage, "manifest": manifest(root),
              "storage_sessions": 1, "remaining_credit_usd": "0", "expires_at": "",
              "execution_approved": False, "checks": {k: False for k in CHECKS}}
    if stage == RENEW:
        if not failed_path or label is not None or batch is not None:
            raise ControlError("Renewal requires only the historical failed review.")
        old, files = historical(root, failed_path)
        result.update(failed_review_path=str(failed_path), evidence_files=files,
                      historical_review_sha256=digest(old), previous_storage_sha256=digest(data[3]),
                      storage_request_limit=100, token_acquisitions=2, max_model_requests=0,
                      max_added_sessions=result["manifest"]["schedule"]["sessions"] + 1)
    else:
        if failed_path or not label:
            raise ControlError("A new window needs its own label and exact logical batch.")
        installed = read_json(root / "token-window-policy.json")
        if installed["manifest"] != result["manifest"]:
            raise ControlError("The confirmed token-window policy must be installed first.")
        underlying = runtime.template(root, "canonical-" + base_stage, label, batch)
        result.update(evaluation=underlying["evaluation"], batch=batch, installed_policy_sha256=digest(installed),
                      storage_request_limit=window_limit(batch), token_acquisitions=3,
                      max_new_predictions=min(POLICY["max_predictions_per_window"], batch["rows"]),
                      max_model_requests=min(POLICY["max_predictions_per_window"], batch["rows"]) * 3,
                      max_windows=window_count(batch))
    return result


def validate(root, review):
    renew = review["stage"] == RENEW
    expected = template(root, review["stage"], None if renew else review["evaluation"]["job_label"],
                        None if renew else review["batch"],
                        external_path(review["failed_review_path"]) if renew else None)
    mutable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected) or any(review[k] != v for k, v in expected.items() if k not in mutable)
            or review["execution_approved"] is not True or review["checks"] != {k: True for k in CHECKS}):
        raise ControlError("Fresh exact token-window consent is required.")
    data = evaluation.inputs(root, "test" if review["stage"] == "window-test" else "validate")
    runtime.legacy.reviewed_expiry(review, data)
    return data


def candidate(old, sessions, review):
    value = copy.deepcopy(old)
    value["previous_storage_sha256"] = digest(old["storage"])
    value["storage"]["max_sessions"] = max(old["storage"]["max_sessions"],
                                           sessions + review["manifest"]["schedule"]["sessions"])
    if value["storage"]["max_sessions"] - old["storage"]["max_sessions"] > review["max_added_sessions"]:
        raise ControlError("Conditional session-only extension exceeds the reviewed ceiling.")
    return value
